"""Log through the host application's normal Python logging configuration."""
import logging


def log_debug(message, component="SYSTEM"):
    logging.getLogger(__name__).debug("[%s] %s", component, message)


def log_info(message, component="SYSTEM"):
    logging.getLogger(__name__).info("[%s] %s", component, message)


def log_warning(message, component="SYSTEM"):
    logging.getLogger(__name__).warning("[%s] %s", component, message)


def log_error(message, component="SYSTEM"):
    logging.getLogger(__name__).error("[%s] %s", component, message)


def driver_message(*parts, sep=" "):
    """Route legacy driver diagnostics through logging so GUI hosts can capture them."""
    message = sep.join(str(part) for part in parts)
    logging.getLogger("smartam.slm.acquisition").info("%s", message)
