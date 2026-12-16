"""An extension built for an extension API version this server does not have."""

from app.extensions import EXTENSION_API_VERSION, Extension

EXTENSION = Extension(api_version=EXTENSION_API_VERSION + 1)
