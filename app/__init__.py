"""Rope Drop Report: ski snow forecast and open terrain."""
import mimetypes

# The bundled fonts are .woff2. Whether Python knows that type depends on the operating system's mime table (Windows and the slim
# Docker image do not), and Starlette's static file server asks Python, so register it here for every platform.
mimetypes.add_type("font/woff2", ".woff2")
