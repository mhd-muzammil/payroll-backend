from django.apps import AppConfig
from django.db.models.signals import post_migrate


class PlayDemoConfig(AppConfig):
    name = "play_demo"

    def ready(self):
        # entrypoint.sh migrates on every start, so every start has its data.
        post_migrate.connect(fill, sender=self)


def fill(**kwargs):
    from .data import fill_demo

    fill_demo()
