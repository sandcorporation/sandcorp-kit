import os

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

from sandcorp_kit.core.wsgi import application

__all__ = ["application"]
