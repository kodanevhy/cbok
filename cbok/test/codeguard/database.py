"""An isolated CodeGuard schema for plain unittest cases."""

import contextlib
from unittest import mock

from django import apps, db

from cbok.test import django_setup


@contextlib.contextmanager
def isolated():
    temporary = db.ConnectionHandler({
        db.DEFAULT_DB_ALIAS: {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"},
    })
    # ORM and transaction modules keep references to the original handler.
    with mock.patch.dict(vars(db.connections), settings=temporary.settings,
                         _connections=temporary._connections):
        django_setup.setup_django_for_tests()
        connection = temporary[db.DEFAULT_DB_ALIAS]
        try:
            with connection.schema_editor() as editor:
                for model in apps.apps.get_app_config("codeguard").get_models():
                    editor.create_model(model)
            yield connection
        finally:
            # Django's SQLite wrapper deliberately ignores close() for :memory:.
            if connection.connection is not None:
                connection.connection.close()
