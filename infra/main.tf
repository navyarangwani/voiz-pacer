# Remediated AWS reference configuration for the VOIZ assessment.
# ECS Fargate service + SQS dial queue + RDS Postgres + CloudWatch.
# The simulator's in-memory asyncio.Queue stands in for the SQS queue below,
# and the SQLite store stands in for RDS.

terraform {
  required_providers {
    aws = {
      source = "hashicorp/aws"
    }
  }
}

provider "aws" {
  region = "ap-south-1" # India (Mumbai) for RBI data localization and DPDP Act 2023 compliance
}

variable "vpc_id" { type = string }
variable "public_subnet_ids" { type = list(string) }
variable "private_subnet_ids" { type = list(string) }
variable "db_password" {
  type      = string
  sensitive = true
}
variable "vendor_api_key" {
  type      = string
  sensitive = true
}

# ---------------------------------------------------------------- queue
resource "aws_sqs_queue" "dial_queue" {
  name = "voiz-pacer-dial-queue"
  # Set visibility timeout to 720s (12m) to comfortably exceed max call duration (600s/10m).
  # Prevents SQS from redelivering in-flight messages while a call is ongoing.
  visibility_timeout_seconds = 720
  message_retention_seconds  = 345600
}

# ---------------------------------------------------------------- database
resource "aws_db_subnet_group" "pacer" {
  name       = "voiz-pacer-db"
  subnet_ids = var.private_subnet_ids
}

resource "aws_security_group" "ecs" {
  name   = "voiz-pacer-ecs"
  vpc_id = var.vpc_id

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_security_group" "db" {
  name   = "voiz-pacer-db"
  vpc_id = var.vpc_id

  ingress {
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [aws_security_group.ecs.id]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_db_instance" "pacer" {
  identifier                = "voiz-pacer-db"
  engine                    = "postgres"
  engine_version            = "16"
  instance_class            = "db.t3.micro"
  allocated_storage         = 20
  db_name                   = "pacer"
  username                  = "pacer_admin"
  password                  = var.db_password
  publicly_accessible       = false
  multi_az                  = true
  storage_encrypted         = true
  backup_retention_period   = 7
  skip_final_snapshot       = false
  final_snapshot_identifier = "voiz-pacer-final"
  deletion_protection       = true
  vpc_security_group_ids    = [aws_security_group.db.id]
  db_subnet_group_name      = aws_db_subnet_group.pacer.name
}

# ---------------------------------------------------------------- logs
resource "aws_cloudwatch_log_group" "pacer" {
  name              = "/ecs/voiz-pacer"
  retention_in_days = 30
}

resource "aws_secretsmanager_secret" "pacer" {
  name = "voiz-pacer/runtime"
}

resource "aws_secretsmanager_secret_version" "pacer" {
  secret_id = aws_secretsmanager_secret.pacer.id
  secret_string = jsonencode({
    DB_URL         = "postgresql://pacer_admin:${var.db_password}@${aws_db_instance.pacer.address}:5432/pacer"
    VENDOR_API_KEY = var.vendor_api_key
  })
}

# ---------------------------------------------------------------- IAM
# Separate task role (runtime container permissions) from execution role (ECS agent permissions)
resource "aws_iam_role" "task" {
  name = "voiz-pacer-task"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "task" {
  name = "voiz-pacer-task-policy"
  role = aws_iam_role.task.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow"
      Action = [
        "sqs:GetQueueAttributes",
        "sqs:ReceiveMessage",
        "sqs:DeleteMessage",
        "sqs:SendMessage",
        "sqs:ChangeMessageVisibility"
      ]
      Resource = aws_sqs_queue.dial_queue.arn
      }, {
      Effect   = "Allow"
      Action   = ["ecs:GetTaskProtection", "ecs:UpdateTaskProtection"]
      Resource = "${replace(aws_ecs_cluster.voiz.arn, ":cluster/", ":task/")}/*"
    }]
  })
}

resource "aws_iam_role" "execution" {
  name = "voiz-pacer-execution"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow"
      Principal = { Service = "ecs-tasks.amazonaws.com" }
      Action    = "sts:AssumeRole"
    }]
  })
}

resource "aws_iam_role_policy" "execution" {
  name = "voiz-pacer-execution-policy"
  role = aws_iam_role.execution.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["secretsmanager:GetSecretValue"]
        Resource = aws_secretsmanager_secret.pacer.arn
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogStream", "logs:PutLogEvents"]
        Resource = "${aws_cloudwatch_log_group.pacer.arn}:*"
      },
      {
        Effect = "Allow"
        Action = [
          "ecr:GetAuthorizationToken",
          "ecr:BatchCheckLayerAvailability",
          "ecr:GetDownloadUrlForLayer",
          "ecr:BatchGetImage"
        ]
        Resource = "*"
      }
    ]
  })
}

# ---------------------------------------------------------------- ECS
resource "aws_ecs_cluster" "voiz" {
  name = "voiz"
}

resource "aws_ecs_task_definition" "pacer" {
  family                   = "voiz-pacer"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 256
  memory                   = 512
  task_role_arn            = aws_iam_role.task.arn
  execution_role_arn       = aws_iam_role.execution.arn

  container_definitions = jsonencode([{
    name      = "pacer"
    image     = "123456789012.dkr.ecr.ap-south-1.amazonaws.com/voiz-pacer:v1.0.0"
    essential = true
    # Fargate max stop timeout is 120s. Gives draining tasks up to 2m to finish active calls.
    # Long calls (up to 10m) require ECS task protection API / container instance protection.
    stopTimeout = 120
    environment = [
      { name = "MAX_CONCURRENCY", value = "40" },
      { name = "REQUIRE_TASK_PROTECTION", value = "true" },
      { name = "RUN_SCHEDULER", value = "true" },
      { name = "SQS_QUEUE_URL", value = aws_sqs_queue.dial_queue.url },
    ]
    secrets = [
      { name = "DB_URL", valueFrom = "${aws_secretsmanager_secret.pacer.arn}:DB_URL::" },
      { name = "VENDOR_API_KEY", valueFrom = "${aws_secretsmanager_secret.pacer.arn}:VENDOR_API_KEY::" },
    ]
    healthCheck = {
      command     = ["CMD", "python", "-m", "pacer.health"]
      interval    = 30
      timeout     = 5
      retries     = 3
      startPeriod = 15
    }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.pacer.name
        awslogs-region        = "ap-south-1"
        awslogs-stream-prefix = "pacer"
      }
    }
  }])
}

resource "aws_ecs_service" "pacer" {
  name            = "voiz-pacer"
  cluster         = aws_ecs_cluster.voiz.id
  task_definition = aws_ecs_task_definition.pacer.arn
  desired_count   = 2 # Production target requires shared state and queue adapters
  launch_type     = "FARGATE"

  network_configuration {
    subnets          = var.private_subnet_ids
    assign_public_ip = false
    security_groups  = [aws_security_group.ecs.id]
  }
}

# ---------------------------------------------------------------- autoscaling
# NOTE ON SCALING:
# The SIP trunk has a hard ceiling of 40 concurrent channels and 30 starts/min.
# CPU-based autoscaling is prohibited because spinning up additional tasks (e.g. 6 tasks)
# causes each task to attempt 40 concurrency (240 total), causing catastrophic 429 storms.
# Desired count is pinned to 2 for high availability. Scaling beyond 2 tasks is only
# permissible when multiple trunks or dynamic distributed channel allocation is introduced.
resource "aws_appautoscaling_target" "pacer" {
  service_namespace  = "ecs"
  resource_id        = "service/${aws_ecs_cluster.voiz.name}/${aws_ecs_service.pacer.name}"
  scalable_dimension = "ecs:service:DesiredCount"
  min_capacity       = 2
  max_capacity       = 2
}
