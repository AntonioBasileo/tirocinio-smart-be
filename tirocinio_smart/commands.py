"""The commands of the server, run by `manage.py`. Each one works on the configured database."""

import argparse
import getpass
import logging.config
import sys
from pathlib import Path

from alembic import command as alembic
from alembic.config import Config as AlembicConfig
from sqlalchemy import select
from sqlalchemy.orm import Session

from config import settings
from tirocinio_smart import oauth
from tirocinio_smart.db import atomic, new_session
from tirocinio_smart.models import Role, User
from tirocinio_smart.validators.common import is_email, password_errors

MIGRATIONS = Path(__file__).resolve().parent / "migrations"

_PASSWORD_ERRORS = {
    "password_too_short": "The password is too short (at least 8 characters).",
    "password_too_common": "The password is too common.",
    "password_too_long": "The password is too long (at most 128 characters).",
}


class CommandError(Exception):
    """A command that cannot go on: its message is shown, without a traceback."""


def alembic_config() -> AlembicConfig:
    """Alembic without a file: the database is the one of the settings (migrations/env.py)."""
    config = AlembicConfig()
    config.set_main_option("script_location", str(MIGRATIONS))
    return config


def migrate(_arguments: argparse.Namespace) -> None:
    alembic.upgrade(alembic_config(), "head")


def check(_arguments: argparse.Namespace) -> None:
    """Builds the application, which refuses wrong settings and routes without an access rule.
    Nothing connects to the database."""
    from api.main import create_app

    create_app()
    print("The configuration is valid")


def _ask_text(label: str, max_length: int) -> str:
    while True:
        value = input(f"{label}: ").strip()
        if value and len(value) <= max_length and "\x00" not in value:
            return value
        print(f"Required, at most {max_length} characters.", file=sys.stderr)


def _ask_password() -> str:
    for _ in range(3):
        password = getpass.getpass("Password: ")
        if password != getpass.getpass("Password (again): "):
            print("The two passwords differ.", file=sys.stderr)
        elif errors := password_errors(password):
            for code in errors:
                print(_PASSWORD_ERRORS[code], file=sys.stderr)
        else:
            return password
    raise CommandError("No password was set")


def _user_by_email(session: Session, email: str) -> User | None:
    return session.scalar(select(User).where(User.email == email.strip().lower()))


def create_superuser(_arguments: argparse.Namespace) -> None:
    """The first administrator."""
    if not sys.stdin.isatty():
        raise CommandError("createsuperuser asks its questions: run it in a terminal")
    with new_session() as session:
        while True:
            email = _ask_text("Email", 254).lower()
            if not is_email(email):
                print("Enter a valid email address.", file=sys.stderr)
            elif _user_by_email(session, email):
                print("A user with this email already exists.", file=sys.stderr)
            else:
                break
        session.commit()  # No transaction stays open while the answers are typed.
        first_name = _ask_text("First name", 100)
        last_name = _ask_text("Last name", 100)
        password = _ask_password()
        with atomic(session):
            user = User(
                email=email,
                first_name=first_name,
                last_name=last_name,
                role=Role.ADMIN,
                status=User.Status.ACTIVE,
                is_superuser=True,
            )
            user.set_password(password)
            session.add(user)
    print("Superuser created")


def change_password(arguments: argparse.Namespace) -> None:
    """The only way back for the last administrator who has lost their password."""
    with new_session() as session:
        if _user_by_email(session, arguments.email) is None:
            raise CommandError("No user with this email")
        session.commit()
        password = _ask_password()
        with atomic(session):
            user = _user_by_email(session, arguments.email)
            if user is None:
                raise CommandError("No user with this email")
            user.set_password(password)  # Ends every sign-in and token.
    print("Password changed")


def create_frontend_client(arguments: argparse.Namespace) -> None:
    """Creates or updates the OAuth2 client of the Angular application."""
    for uri in arguments.redirect_uris:
        scheme, separator, rest = uri.partition("://")
        if (
            scheme.lower() not in settings.REDIRECT_URI_SCHEMES
            or not (separator and rest and rest[0] not in "/?#")
            or "#" in uri
            or any(character.isspace() or not character.isprintable() for character in uri)
        ):
            schemes = " or ".join(settings.REDIRECT_URI_SCHEMES)
            raise CommandError(f"A redirect URI is an absolute {schemes} address, no fragment")
    with new_session() as session:
        oauth.register_client(session, arguments.redirect_uris)
    print(f"Client {settings.FRONTEND_CLIENT_ID} saved")


def clear_tokens(_arguments: argparse.Namespace) -> None:
    """Forgets the codes and tokens that can no longer be used."""
    with new_session() as session, atomic(session):
        oauth.purge_ended(session)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="manage.py", description="Tirocinio Smart")
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    def add(name: str, run, help_text: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name, help=help_text, description=help_text)
        added.set_defaults(run=run)
        return added

    add("check", check, "Check the configuration, without connecting to the database.")
    add("migrate", migrate, "Create or update the tables of the database.")
    add("createsuperuser", create_superuser, "Create the first administrator.")
    add("changepassword", change_password, "Set the password of a user.").add_argument("email")
    client = add(
        "create_frontend_client",
        create_frontend_client,
        "Create or update the public OAuth2 client of the front end.",
    )
    client.add_argument("redirect_uris", nargs="+", metavar="REDIRECT_URI")
    add("cleartokens", clear_tokens, "Delete the codes and tokens that have ended.")
    return parser


def main(argv: list[str] | None = None) -> None:
    arguments = _parser().parse_args(argv)
    logging.config.dictConfig(settings.LOGGING)
    try:
        arguments.run(arguments)
    except CommandError as error:
        sys.exit(f"Error: {error}")
    except KeyboardInterrupt:
        sys.exit(1)
