"""The people and things of the domain tests, and authenticated calls to the API."""

import json
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import inspect, select, text

from tests.browser import Browser
from tests.support import OAuthTestCase, db, make_host_organization, make_user, save
from tirocinio_smart.db import atomic, engine
from tirocinio_smart.models import (
    AppSettings,
    Internship,
    Offer,
    RegisterEntry,
    Role,
    TraineeProfile,
    User,
)
from tirocinio_smart.services.common import temporary_passwords

A_DAY = date(2026, 3, 10)
# When the internships that have been active started: before every day of the tests.
STARTED = datetime(2026, 1, 1, 8, tzinfo=UTC)


def json_body(body):
    return json.dumps(body).encode()


def make_trainee(email, code, promoter_tutor=None, **fields):
    user = make_user(email, Role.TRAINEE, **fields)
    save(TraineeProfile(user=user, trainee_code=code, promoter_tutor=promoter_tutor))
    return user


def make_organization_with(email, name, vat_number):
    return make_host_organization(email, vat_number, name, first_name="Dele", last_name=name)


def make_offer(host_organization, **fields):
    fields.setdefault("title", "Stage")
    fields.setdefault("description", "Descrizione")
    fields.setdefault("required_hours", 4)
    if "host_tutor" not in fields:
        tutors = select(User).where(User.host_organization_id == host_organization.id)
        fields["host_tutor"] = getattr(host_organization, "host_tutor", None) or db().scalar(
            tutors.order_by(User.email)
        )
    return save(Offer(host_organization=host_organization, **fields))


def make_internship(trainee, promoter_tutor, offer, status="ACTIVE", **fields):
    fields.setdefault("required_hours", offer.required_hours)
    if status in ("ACTIVE", "COMPLETED", "INTERRUPTED"):
        fields.setdefault("started_at", STARTED)
    return save(
        Internship(
            trainee=trainee, promoter_tutor=promoter_tutor, offer=offer, status=status, **fields
        )
    )


def make_entry(internship, start=9, end=11, day=A_DAY, status="PENDING", **fields):
    fields.setdefault("created_by", internship.trainee)
    fields.setdefault("activity", "Lavoro")
    return save(
        RegisterEntry(
            internship=internship,
            date=day,
            start_time=time(start),
            end_time=time(end),
            minutes=(end - start) * 60,
            status=status,
            **fields,
        )
    )


def entry_body(start="09:00", end="11:00", day=A_DAY, activity="Lavoro"):
    return {"date": str(day), "startTime": start, "endTime": end, "activity": activity}


def set_rules(**values):
    """As saved by an administrator, by the names of the columns."""
    row = db().get(AppSettings, 1) or AppSettings(id=1)
    for name, value in values.items():
        setattr(row, name, value)
    save(row)


def app_settings_body(version=1, **changes):
    """The settings of a new copy, with `changes` given by the name of the JSON property."""
    features = {"feedback": True, "proposals": True, "recommendations": True}
    rules = {
        "traineeCodeRequired": False,
        "registerMaxHoursPerDay": None,
        "registerWeekendsAllowed": True,
        "registerEntryDeadlineDays": None,
    }
    for name, value in changes.items():
        (features if name in features else rules)[name] = value
    return {"version": version, "features": features, "rules": rules}


def offer_body(**fields):
    return {
        "hostTutorId": None,
        "title": "Sviluppo",
        "description": "Descrizione",
        "requiredHours": 100,
        "hardSkills": ["Java"],
        "softSkills": [],
        "location": None,
        "status": "OPEN",
    } | fields


def yesterday():
    return date.today() - timedelta(days=2)


def give_temporary_password(user):
    """As an administrator would, and returns it."""
    session = db()
    with atomic(session):
        return temporary_passwords.issue(session, user).password


def database_rows():
    """Every row of every table, as text."""
    found = []
    with engine().connect() as connection:
        for table in inspect(connection).get_table_names():
            rows = connection.execute(text(f'SELECT * FROM "{table}"'))  # noqa: S608
            found += [(table, str(tuple(row))) for row in rows]
    return found


class ApiTestCase(OAuthTestCase):
    def setUp(self):
        super().setUp()
        self._bearers = {}

    def bearer(self, user):
        """A token obtained through the real flow, once per user and test."""
        if user.pk not in self._bearers:
            token = self.tokens_for(user, Browser())["access_token"]
            self._bearers[user.pk] = {"authorization": f"Bearer {token}"}
        return self._bearers[user.pk]

    def call(self, user, method, path, body=None):
        headers = dict(self.bearer(user)) if user else {}
        data = b""
        if body is not None:
            headers["content-type"] = "application/json"
            data = body if isinstance(body, bytes) else json_body(body)
        return Browser().request(method, path, data, headers)

    def ok(self, user, method, path, body=None, status=200):
        response = self.call(user, method, path, body)
        self.assertEqual(response.status_code, status, response.content)
        return response.json() if response.content else None

    def refused(self, user, method, path, status, code, body=None, field=None):
        response = self.call(user, method, path, body)
        self.assert_problem(response, status, code)
        if field:
            self.assertEqual(
                [error["field"] for error in response.json()["errors"]], [field], response.content
            )
        return response


class WorldTestCase(ApiTestCase):
    """Two of each: what one owns, the other must not even know about."""

    def setUp(self):
        super().setUp()
        self.admin = make_user("admin@ente.test", Role.ADMIN)
        self.promoter_tutor = make_user("prof@ente.test", Role.PROMOTER_TUTOR, last_name="Bianchi")
        self.other_promoter_tutor = make_user(
            "prof2@ente.test", Role.PROMOTER_TUTOR, last_name="Verdi"
        )
        self.trainee = make_trainee("s1@studenti.ente.test", "0512100001", self.promoter_tutor)
        self.other_trainee = make_trainee(
            "s2@studenti.ente.test", "0512100002", self.other_promoter_tutor
        )
        self.host_organization = make_organization_with("hr@acme.test", "Acme", "IT001")
        self.other_host_organization = make_organization_with("hr@other.test", "Other", "IT002")
        self.host_tutor = self.host_organization.host_tutor
        self.other_host_tutor = self.other_host_organization.host_tutor
        self.offer = make_offer(self.host_organization)

    def internship(self, status="ACTIVE", trainee=None, promoter_tutor=None, offer=None, **fields):
        return make_internship(
            trainee or self.trainee,
            promoter_tutor or self.promoter_tutor,
            offer or self.offer,
            status,
            **fields,
        )
