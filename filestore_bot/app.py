"""Application factory and dependency wiring."""

from pyrogram import Client

from .config import Settings
from .database import create_database
from .handlers.admin import register_admin_handlers
from .handlers.famgateway import register_famgateway_handlers
from .handlers.payments import register_payment_handlers
from .handlers.user import register_user_handlers
from .services.files import FileService
from .services.famgateway import FamGatewayService
from .services.force_subscriptions import ForceSubscriptionService
from .services.links import LinkService
from .services.subscriptions import SubscriptionService
from .services.shortener import ShortenerService
from .state import BatchState


def create_app(settings: Settings) -> Client:
    app, _payment_app, _subscriptions = create_app_with_services(settings)
    return app


def create_app_with_services(settings: Settings) -> tuple[Client, Client, SubscriptionService]:
    app = Client(
        "filestore",
        api_id=settings.api_id,
        api_hash=settings.api_hash,
        bot_token=settings.bot_token,
        workers=settings.workers,
        in_memory=True,
    )
    database = create_database(settings)
    users = database.users
    links = LinkService(settings)
    files = FileService(settings)
    subscriptions = SubscriptionService(database, settings)
    shortener = ShortenerService(database, settings)
    force_subscriptions = ForceSubscriptionService(database)
    famgateway = FamGatewayService(settings)
    register_user_handlers(app, settings, users, links, files, subscriptions, force_subscriptions, shortener)
    fmg_poll_task = register_famgateway_handlers(app, settings, subscriptions, famgateway)
    register_admin_handlers(app, settings, links, files, BatchState(), subscriptions, force_subscriptions, shortener)
    payment_app = Client(
        "filestore-payment",
        api_id=settings.api_id,
        api_hash=settings.api_hash,
        bot_token=settings.payment_bot_token,
        workers=settings.workers,
        in_memory=True,
    )
    register_payment_handlers(payment_app, settings, subscriptions)
    app._fmg_poll_task = fmg_poll_task
    return app, payment_app, subscriptions
