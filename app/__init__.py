"""Initialize process protection before configuration or key-bearing modules."""

from app.process_guard import protect_parent_process

protect_parent_process()
