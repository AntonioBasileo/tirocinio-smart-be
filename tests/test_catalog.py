"""Offers, default hours, trainee profile, proposals and paged lists (contract §1, §5, §6)."""

from unittest import mock
from uuid import uuid4

from django.db.models import QuerySet

from tests.support import make_user
from tests.world import (
    WorldTestCase,
    make_offer,
    make_trainee,
    offer_body,
)
from tirocinio_smart.models import (
    Internship,
    InternshipHoursSettings,
    Offer,
    Proposal,
    Role,
    TraineeProfile,
)


class OfferTests(WorldTestCase):
    def test_the_offer_of_a_host_tutor_is_theirs_whatever_is_asked(self):
        for asked in (self.other_host_tutor.id, self.admin.id, uuid4(), None):
            with self.subTest(hostTutorId=asked):
                body = offer_body(hostTutorId=asked and str(asked), location="  ")
                made = self.ok(self.host_tutor, "POST", "/api/offers", body, 201)
                self.assertEqual(
                    (made["hostOrganization"]["name"], made["hostTutor"]["id"]),
                    ("Acme", str(self.host_tutor.id)),
                )
                self.assertIsNone(made["location"])

    def test_the_admin_must_name_an_active_host_tutor(self):
        off = make_user(
            "off@acme.test",
            Role.HOST_TUTOR,
            status="DISABLED",
            host_organization=self.host_organization,
        )
        before = Offer.objects.count()
        for asked in (None, self.admin.id, off.id, uuid4()):
            with self.subTest(hostTutorId=asked):
                self.refused(
                    self.admin,
                    "POST",
                    "/api/offers",
                    422,
                    "HOST_TUTOR_REQUIRED",
                    offer_body(hostTutorId=asked and str(asked)),
                    "hostTutorId",
                )
        self.assertEqual(Offer.objects.count(), before)
        body = offer_body(hostTutorId=str(self.other_host_tutor.id))
        made = self.ok(self.admin, "POST", "/api/offers", body, 201)
        self.assertEqual(made["hostOrganization"]["name"], "Other")

    def test_no_new_offer_without_agreement_but_the_old_ones_can_be_edited(self):
        self.host_organization.agreement_status = "INACTIVE"
        self.host_organization.save()
        body = offer_body(hostTutorId=str(self.host_tutor.id))
        for user in (self.admin, self.host_tutor):
            self.refused(user, "POST", "/api/offers", 409, "AGREEMENT_INACTIVE", body)
        self.ok(self.host_tutor, "PUT", f"/api/offers/{self.offer.id}", offer_body())
        self.assertEqual(Offer.objects.count(), 1)

    def test_only_the_admin_changes_the_tutor_within_the_organization(self):
        path = f"/api/offers/{self.offer.id}"
        colleague = make_user(
            "collega@acme.test", Role.HOST_TUTOR, host_organization=self.host_organization
        )
        body = offer_body(hostTutorId=str(colleague.id), title="Mio")
        made = self.ok(self.host_tutor, "PUT", path, body)
        self.assertEqual((made["hostTutor"]["id"], made["title"]), (str(self.host_tutor.id), "Mio"))
        for bad in (self.other_host_tutor.id, self.admin.id, uuid4()):
            with self.subTest(hostTutorId=bad):
                body = offer_body(hostTutorId=str(bad), title="No")
                self.refused(self.admin, "PUT", path, 422, "VALIDATION_ERROR", body, "hostTutorId")
        self.assertEqual(Offer.objects.get(pk=self.offer.pk).title, "Mio")
        made = self.ok(self.admin, "PUT", path, offer_body(hostTutorId=str(colleague.id)))
        self.assertEqual(
            (made["hostTutor"]["id"], made["hostOrganization"]["name"]),
            (str(colleague.id), "Acme"),
        )
        self.refused(self.host_tutor, "GET", path, 404, "NOT_FOUND")
        self.refused(self.host_tutor, "PUT", path, 404, "NOT_FOUND", offer_body())
        self.ok(colleague, "GET", path)

    def test_skills_are_cleaned_and_limited(self):
        thirty = [f"s{i}" for i in range(30)]
        body = offer_body(hardSkills=[*thirty, "S0", " s1 "], softSkills=["x" * 50, " "])
        made = self.ok(self.host_tutor, "POST", "/api/offers", body, 201)
        self.assertEqual((made["hardSkills"], made["softSkills"]), (thirty, ["x" * 50]))
        for fields, code in (
            ({"hardSkills": [*thirty, "one more"]}, "TOO_MANY_SKILLS"),
            ({"softSkills": ["x" * 51]}, "SKILL_TOO_LONG"),
        ):
            self.refused(self.host_tutor, "POST", "/api/offers", 422, code, offer_body(**fields))

    def test_field_limits(self):
        for field, value in (
            ("requiredHours", 0),
            ("requiredHours", -1),
            ("requiredHours", 1.5),
            ("requiredHours", "100"),
            ("requiredHours", 10001),
            ("title", " "),
            ("title", "x" * 201),
            ("description", "x" * 5001),
            ("location", "x" * 201),
            ("degreeLevel", "BACHELOR"),
            ("status", "DRAFT"),
        ):
            with self.subTest(field=field, value=str(value)[:10]):
                body = offer_body(**{field: value})
                self.refused(
                    self.host_tutor, "POST", "/api/offers", 422, "VALIDATION_ERROR", body, field
                )

    def test_who_sees_which_offers(self):
        closed = make_offer(self.host_organization, title="Chiusa", status="CLOSED")
        self.other_host_organization.agreement_status = "INACTIVE"
        self.other_host_organization.save()
        hidden = make_offer(self.other_host_organization, title="Senza convenzione")

        def titles(user, query=""):
            return [o["title"] for o in self.ok(user, "GET", f"/api/offers{query}")["items"]]

        for user in (self.trainee, self.promoter_tutor):
            self.assertEqual(titles(user), ["Stage"])
            self.assertEqual(titles(user, "?status=CLOSED"), [])
            for offer in (closed, hidden):
                self.refused(user, "GET", f"/api/offers/{offer.id}", 404, "NOT_FOUND")
        self.assertEqual(titles(self.host_tutor), ["Chiusa", "Stage"])
        self.assertEqual(titles(self.other_host_tutor), ["Senza convenzione"])
        self.assertEqual(len(titles(self.admin)), 3)
        self.assertEqual(titles(self.admin, "?status=CLOSED"), ["Chiusa"])
        self.assertEqual(
            titles(self.host_tutor, f"?hostOrganizationId={self.other_host_organization.id}"), []
        )
        self.assertEqual(titles(self.admin, "?hostOrganizationId=nonsense"), [])

    def test_search_and_filters(self):
        make_offer(
            self.other_host_organization,
            title="Analisi",
            hard_skills=["Python"],
            soft_skills=["Ascolto"],
        )

        def titles(query):
            found = self.ok(self.trainee, "GET", f"/api/offers?{query}")
            return [o["title"] for o in found["items"]]

        for query in ("q=analisi", "q=OTHER", "q=python", "q=ascolto"):
            with self.subTest(query=query):
                self.assertEqual(titles(query), ["Analisi"])
        self.assertEqual(titles("q=python+acme"), [])
        self.assertEqual(titles("sort=title,desc"), ["Stage", "Analisi"])


class PageTests(WorldTestCase):
    def test_shape_and_bounds(self):
        for index in range(24):
            make_offer(self.host_organization, title=f"T{index:02}")
        found = self.ok(self.trainee, "GET", "/api/offers")
        self.assertEqual(
            (found["page"], found["size"], found["total"], len(found["items"])), (0, 20, 25, 20)
        )
        last = self.ok(self.trainee, "GET", "/api/offers?page=2&size=10")
        self.assertEqual(len(last["items"]), 5)
        self.ok(self.trainee, "GET", "/api/offers?size=100")
        for query, field in (
            ("size=101", "size"),
            ("size=0", "size"),
            ("page=-1", "page"),
            ("page=x", "page"),
            (f"q={'x' * 101}", "q"),
            ("q=%00", "q"),
            ("sort=description", "sort"),
            ("sort=title,up", "sort"),
            ("sort=host_organization__host_tutor__password", "sort"),
        ):
            with self.subTest(query=query[:30]):
                self.refused(
                    self.trainee,
                    "GET",
                    f"/api/offers?{query}",
                    422,
                    "VALIDATION_ERROR",
                    field=field,
                )

    def test_the_sort_fields_of_the_contract(self):
        for path, user, fields in (
            ("/api/users", self.admin, ("lastName", "firstName", "email", "status")),
            ("/api/trainees", self.promoter_tutor, ("lastName", "firstName")),
            ("/api/host-organizations", self.admin, ("name", "city", "agreementStatus")),
            ("/api/offers", self.admin, ("title", "requiredHours")),
            ("/api/internships", self.admin, ("requestedAt", "status")),
        ):
            for field in fields:
                for suffix in ("", ",asc", ",desc"):
                    with self.subTest(path=path, field=field, suffix=suffix):
                        self.ok(user, "GET", f"{path}?sort={field}{suffix}")

    def test_host_organizations_filter_and_search(self):
        self.other_host_organization.agreement_status = "INACTIVE"
        self.other_host_organization.city = "Salerno"
        self.other_host_organization.save()
        for query in ("agreementStatus=INACTIVE", "q=salerno", "q=it002", "q=OTH"):
            with self.subTest(query=query):
                found = self.ok(self.admin, "GET", f"/api/host-organizations?{query}")
                self.assertEqual([c["name"] for c in found["items"]], ["Other"])


class HourSettingsTests(WorldTestCase):
    PATH = "/api/settings/internship-hours"

    def test_defaults_then_saved_values(self):
        self.assertEqual(self.ok(self.trainee, "GET", self.PATH), {"hours": 300})
        body = {"hours": 150}
        self.assertEqual(self.ok(self.admin, "PUT", self.PATH, body), body)
        self.assertEqual(self.ok(self.host_tutor, "GET", self.PATH), body)
        for bad in (0, -1, 1.5, "10", 10001):
            self.refused(
                self.admin,
                "PUT",
                self.PATH,
                422,
                "VALIDATION_ERROR",
                {"hours": bad},
                "hours",
            )

    def rows(self):
        return list(InternshipHoursSettings.objects.values_list("hours", flat=True))

    def put(self, hours):
        body = {"hours": hours}
        self.assertEqual(self.ok(self.admin, "PUT", self.PATH, body), body)

    def test_the_single_row_is_created_then_updated(self):
        self.assertEqual(self.rows(), [])
        self.put(300)
        self.assertEqual(self.rows(), [300])
        self.put(111)
        self.put(111)
        self.assertEqual(self.rows(), [111])

    def test_another_change_just_before_the_write(self):
        """The last one wins, whether the row was there or the other request has just made it."""
        real = QuerySet.select_for_update
        for present in (True, False):
            InternshipHoursSettings.objects.all().delete()
            if present:
                self.put(300)
            done = []

            def meanwhile(queryset, *args, done=done, **kwargs):
                if queryset.model is InternshipHoursSettings and not done:
                    done.append(True)  # Also stops the recursion: the other change locks too.
                    InternshipHoursSettings.objects.update_or_create(pk=1, defaults={"hours": 10})
                return real(queryset, *args, **kwargs)

            with (
                self.subTest(row_present=present),
                mock.patch.object(
                    QuerySet, "select_for_update", autospec=True, side_effect=meanwhile
                ),
            ):
                self.put(300)
                self.assertEqual(done, [True], "the other change never happened")
                self.assertEqual(self.rows(), [300])

    def test_json_only(self):
        headers = self.bearer(self.admin) | {"content-type": "text/plain"}
        from tests.browser import Browser

        response = Browser().request("PUT", self.PATH, b'{"hours":1}', headers)
        self.assert_problem(response, 415, "UNSUPPORTED_MEDIA_TYPE")


class ProfileTests(WorldTestCase):
    PATH = "/api/me/trainee-profile"

    def body(self, promoter_tutor=None, **fields):
        return {
            "promoterTutorId": str(promoter_tutor.id) if promoter_tutor else None,
            "hardSkills": [],
            "softSkills": [],
        } | fields

    def test_choose_change_and_remove_the_promoter_tutor(self):
        made = self.ok(self.trainee, "PUT", self.PATH, self.body(self.other_promoter_tutor))
        self.assertEqual(made["promoterTutor"]["id"], str(self.other_promoter_tutor.id))
        self.assertIsNone(self.ok(self.trainee, "PUT", self.PATH, self.body())["promoterTutor"])
        self.assertEqual(self.ok(self.trainee, "GET", self.PATH)["traineeCode"], "0512100001")

    def test_only_active_promoter_tutors_can_be_chosen(self):
        off = make_user("off@ente.test", Role.PROMOTER_TUTOR, status="DISABLED")
        names = [p["lastName"] for p in self.ok(self.trainee, "GET", "/api/promoter-tutors")]
        self.assertEqual(names, ["Bianchi", "Verdi"])
        for bad in (off, self.admin, self.other_trainee):
            self.refused(
                self.trainee,
                "PUT",
                self.PATH,
                422,
                "VALIDATION_ERROR",
                self.body(bad),
                "promoterTutorId",
            )

    def test_locked_while_an_internship_is_open(self):
        for status in ("PENDING_HOST", "PENDING_PROMOTER", "ACTIVE"):
            Internship.objects.all().delete()
            self.internship(status)
            for promoter_tutor in (self.other_promoter_tutor, None):
                with self.subTest(status=status, promoter_tutor=promoter_tutor):
                    body = self.body(promoter_tutor, hardSkills=["Go"])
                    self.refused(self.trainee, "PUT", self.PATH, 409, "PROMOTER_TUTOR_LOCKED", body)
            self.assertEqual(TraineeProfile.objects.get(user=self.trainee).hard_skills, [])
        body = self.body(self.promoter_tutor, hardSkills=["Go"])
        self.assertEqual(self.ok(self.trainee, "PUT", self.PATH, body)["hardSkills"], ["Go"])

    def test_the_former_promoter_tutor_keeps_only_the_proposals_sent(self):
        done = self.internship("COMPLETED")
        made = self.ok(
            self.promoter_tutor,
            "POST",
            "/api/proposals",
            {"traineeId": str(self.trainee.id), "offerId": str(self.offer.id)},
            201,
        )
        self.ok(self.trainee, "PUT", self.PATH, self.body(self.other_promoter_tutor))
        base = f"/api/internships/{done.id}"
        for path in (base, base + "/register", base + "/feedback"):
            with self.subTest(path=path):
                self.refused(self.promoter_tutor, "GET", path, 404, "NOT_FOUND")
                self.ok(self.other_promoter_tutor, "GET", path)
        self.assertEqual(self.ok(self.promoter_tutor, "GET", "/api/internships")["total"], 0)
        path = f"/api/trainees/{self.trainee.id}"
        self.refused(self.promoter_tutor, "GET", path, 404, "NOT_FOUND")
        sent = self.ok(self.promoter_tutor, "GET", "/api/proposals")
        self.assertEqual([p["id"] for p in sent], [made["id"]])
        self.assertEqual(self.ok(self.other_promoter_tutor, "GET", "/api/proposals"), [])
        self.assertEqual(len(self.ok(self.trainee, "GET", "/api/proposals")), 1)

    def test_the_list_of_followed_trainees(self):
        make_trainee("s3@studenti.ente.test", "0777", self.promoter_tutor, first_name="Zeno")
        for query, total in (("", 2), ("?q=0777", 1), ("?q=zeno", 1), ("?q=0512100002", 0)):
            with self.subTest(query=query):
                found = self.ok(self.promoter_tutor, "GET", f"/api/trainees{query}")
                self.assertEqual(found["total"], total)


class ProposalTests(WorldTestCase):
    def propose(self, offer=None, trainee=None, message=None, status=201):
        body = {
            "traineeId": str((trainee or self.trainee).id),
            "offerId": str((offer or self.offer).id),
            "message": message,
        }
        return self.ok(self.promoter_tutor, "POST", "/api/proposals", body, status)

    def test_to_an_own_trainee_for_an_available_offer(self):
        made = self.propose(message="  ")
        self.assertIsNone(made["message"])
        self.assertEqual(made["offer"]["id"], str(self.offer.id))
        closed = make_offer(self.host_organization, status="CLOSED")
        self.assertEqual(self.propose(closed, status=409)["code"], "OFFER_NOT_AVAILABLE")
        self.propose(trainee=self.other_trainee, status=404)
        self.host_organization.agreement_status = "INACTIVE"
        self.host_organization.save()
        self.assertEqual(self.propose(status=409)["code"], "OFFER_NOT_AVAILABLE")
        self.assertEqual(Proposal.objects.count(), 1)

    def test_the_filter_only_narrows(self):
        self.propose()
        Proposal.objects.create(
            trainee=self.other_trainee, promoter_tutor=self.other_promoter_tutor, offer=self.offer
        )

        def trainees(user, query=""):
            found = self.ok(user, "GET", f"/api/proposals{query}")
            return [p["trainee"]["id"] for p in found]

        mine = [str(self.trainee.id)]
        self.assertEqual(trainees(self.promoter_tutor), mine)
        self.assertEqual(trainees(self.promoter_tutor, f"?traineeId={self.trainee.id}"), mine)
        for value in (self.other_trainee.id, "nonsense"):
            self.assertEqual(trainees(self.promoter_tutor, f"?traineeId={value}"), [])
        self.assertEqual(trainees(self.trainee, f"?traineeId={self.other_trainee.id}"), [])
        self.assertEqual(trainees(self.trainee), mine)
