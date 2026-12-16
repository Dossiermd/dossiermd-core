# app/services/inbound_mail/__init__.py
"""Email in: forwarded email → an encrypted Inbox → filed documents, lab results and events.

Deliberately EMPTY: the sandbox child (app/services/mail_split_worker.py) imports
``mime_split`` through this package, so nothing here may pull in config, the DB or the KMS.
"""
