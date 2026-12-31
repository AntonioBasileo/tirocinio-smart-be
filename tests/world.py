"""The people and things of the domain tests, and authenticated calls to the API."""

import json
from datetime import UTC, date, datetime, time, timedelta

from django.db import connection, transaction

from tests.browser import Browser
from tests.support import OAuthTestCase, make_user
from tirocinio.models import (
    Company,
    Internship,
    Offer,
    RegisterEntry,
    Role,
    StudentProfile,
)
from tirocinio.services.common import temporary_passwords

A_DAY = date(2026, 3, 10)
# When the internships that have been active started: before every day of the tests.
STARTED = datetime(2026, 1, 1, 8, tzinfo=UTC)


def json_body(body):
    return json.dumps(body).encode()


def make_student(email, number, professor=None, level="BACHELOR", **fields):
    user = make_user(email, Role.STUDENT, **fields)
    StudentProfile.objects.create(
        user=user, student_number=number, degree_level=level, professor=professor
    )
    return user


def make_company_with(email, name, vat_number):
    delegate = make_user(email, Role.COMPANY, first_name="Dele", last_name=name)
    return Company.objects.create(name=name, vat_number=vat_number, delegate=delegate)


def make_offer(company, **fields):
    fields.setdefault("title", "Stage")
    fields.setdefault("description", "Descrizione")
    fields.setdefault("degree_level", "BACHELOR")
    fields.setdefault("required_hours", 4)
    return Offer.objects.create(company=company, **fields)


def make_internship(student, professor, offer, status="ACTIVE", **fields):
    fields.setdefault("required_hours", offer.required_hours)
    if status in ("ACTIVE", "COMPLETED", "INTERRUPTED"):
        fields.setdefault("started_at", STARTED)
    return Internship.objects.create(
        student=student, professor=professor, offer=offer, status=status, **fields
    )


def make_entry(internship, start=9, end=11, day=A_DAY, status="PENDING", **fields):
    fields.setdefault("created_by", internship.student)
    fields.setdefault("activity", "Lavoro")
    return RegisterEntry.objects.create(
        internship=internship,
        date=day,
        start_time=time(start),
        end_time=time(end),
        minutes=(end - start) * 60,
        status=status,
        **fields,
    )


def entry_body(start="09:00", end="11:00", day=A_DAY, activity="Lavoro"):
    return {"date": str(day), "startTime": start, "endTime": end, "activity": activity}


def offer_body(**fields):
    return {
        "companyId": None,
        "title": "Sviluppo",
        "description": "Descrizione",
        "degreeLevel": "BACHELOR",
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
    with transaction.atomic():
        return temporary_passwords.issue(user).password


def database_rows():
    """Every row of every table, as text."""
    found = []
    with connection.cursor() as cursor:
        for table in connection.introspection.table_names(cursor):
            cursor.execute(f'SELECT * FROM "{table}"')  # noqa: S608  (names of the schema)
            found += [(table, str(row)) for row in cursor.fetchall()]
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
        self.admin = make_user("admin@unisa.it", Role.ADMIN)
        self.professor = make_user("prof@unisa.it", Role.PROFESSOR, last_name="Bianchi")
        self.other_professor = make_user("prof2@unisa.it", Role.PROFESSOR, last_name="Verdi")
        self.student = make_student("s1@studenti.unisa.it", "0512100001", self.professor)
        self.other_student = make_student(
            "s2@studenti.unisa.it", "0512100002", self.other_professor
        )
        self.company = make_company_with("hr@acme.test", "Acme", "IT001")
        self.other_company = make_company_with("hr@other.test", "Other", "IT002")
        self.delegate = self.company.delegate
        self.other_delegate = self.other_company.delegate
        self.offer = make_offer(self.company)

    def internship(self, status="ACTIVE", student=None, professor=None, offer=None, **fields):
        return make_internship(
            student or self.student,
            professor or self.professor,
            offer or self.offer,
            status,
            **fields,
        )
