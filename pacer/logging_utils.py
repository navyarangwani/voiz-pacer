import logging
import os


def setup_logging(path: str = "logs/pacer.log", *, console=False, append=False) -> logging.Logger:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    logger = logging.getLogger("pacer")
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.INFO)
    fh = logging.FileHandler(path, mode="a" if append else "w", encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    logger.addHandler(fh)
    if console:
        logger.addHandler(logging.StreamHandler())
    logger.propagate = False
    return logger
