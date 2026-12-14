"""Email each person a digest of what is still unread, and post to Slack and Discord
what the background sender missed or must retry. Run it once a minute."""

from django.core.management.base import BaseCommand

from dev_tickets import chat, conf, notify


class Command(BaseCommand):
    help = "Send dev-ticket digest emails, and post ticket changes still due to chat."

    def handle(self, *args, **options):
        if conf.mode() == "client":
            self.stdout.write("This install is a dev-tickets client; the hub sends the mail.")
            return
        sent = notify.deliver()
        if options["verbosity"] > 1 or sent:
            self.stdout.write(f"Sent {sent} digest(s).")
        posted = chat.send_due()
        if options["verbosity"] > 1 or posted:
            self.stdout.write(f"Posted {posted} chat message(s).")
