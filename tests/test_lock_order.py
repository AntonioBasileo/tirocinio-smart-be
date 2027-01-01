"""The order in which the rows are locked (services/trainee.py): administrators, host organization,
offer, any other user, trainee profile, internship.

SQLite locks no rows, so a deadlock cannot happen here: what is observed is the order of the
locking queries.
"""

from contextlib import contextmanager
from unittest import mock

from django.db.models import QuerySet

from tests.world import WorldTestCase, make_offer
from tirocinio_smart.models import (
    HostOrganization,
    Internship,
    Offer,
    TraineeProfile,
    User,
)


@contextmanager
def locks():
    """Every locking query as it runs: the model, the rows it took and the order it asked for."""
    found = []
    real = QuerySet._fetch_all

    def spy(queryset):
        first = queryset._result_cache is None
        real(queryset)
        if first and queryset.query.select_for_update:
            rows = [getattr(row, "pk", row) for row in queryset._result_cache]
            found.append((queryset.model, rows, queryset.query.order_by))

    with mock.patch.object(QuerySet, "_fetch_all", autospec=True, side_effect=spy):
        yield found


class RequestLockTests(WorldTestCase):
    def request(self, status=201):
        body = {"offerId": str(self.offer.id)}
        return self.ok(self.trainee, "POST", "/api/internships", body, status)

    def test_organization_and_offer_before_the_promoter_tutor_and_the_profile(self):
        self.bearer(self.trainee)
        with locks() as found:
            self.request()
        self.assertEqual(
            [(model, rows) for model, rows, _ in found],
            [
                (HostOrganization, [self.host_organization.pk]),
                (Offer, [self.offer.pk]),
                (User, [self.promoter_tutor.pk]),
                (TraineeProfile, [self.trainee.pk]),
            ],
        )

    def meanwhile(self, change):
        """`change` happens after the first read of the profile and before any lock."""
        real = HostOrganization.objects.select_for_update
        done = []

        def before_the_lock(*args, **kwargs):
            done.append(change())
            return real(*args, **kwargs)

        self.bearer(self.trainee)
        with mock.patch.object(
            HostOrganization.objects, "select_for_update", side_effect=before_the_lock
        ):
            answer = self.request(409)
        self.assertEqual(len(done), 1)
        self.assertFalse(Internship.objects.exists())
        return answer["code"]

    def deactivate_the_promoter_tutor(self):
        User.objects.filter(pk=self.promoter_tutor.pk).update(status="DISABLED")

    def test_the_promoter_tutor_deactivated_meanwhile(self):
        code = self.meanwhile(self.deactivate_the_promoter_tutor)
        self.assertEqual(code, "PROMOTER_TUTOR_REQUIRED")

    def test_the_promoter_tutor_changed_meanwhile(self):
        code = self.meanwhile(
            lambda: TraineeProfile.objects.filter(user=self.trainee).update(
                promoter_tutor=self.other_promoter_tutor
            )
        )
        self.assertEqual(code, "PROMOTER_TUTOR_REQUIRED")

    def test_the_offer_is_checked_before_the_promoter_tutor(self):
        def both():
            self.deactivate_the_promoter_tutor()
            Offer.objects.filter(pk=self.offer.pk).update(status="CLOSED")

        self.assertEqual(self.meanwhile(both), "OFFER_NOT_AVAILABLE")


class ErasureLockTests(WorldTestCase):
    def erase(self):
        self.bearer(self.admin)
        path = f"/api/users/{self.trainee.id}/erase"
        with locks() as found:
            self.ok(self.admin, "POST", path, {"confirmEmail": self.trainee.email}, 204)
        return found

    def assert_order(self, found, organizations, internships):
        self.assertEqual(
            [model for model, _, _ in found],
            [User, HostOrganization, User, TraineeProfile, Internship],
        )
        administrators, locked, trainee, profile, own = found
        self.assertEqual(administrators[1], [self.admin.pk])
        # Always in the same order, so that two erasures cannot wait for each other.
        self.assertEqual((set(locked[1]), locked[2]), (organizations, ("pk",)))
        self.assertEqual((trainee[1], profile[1]), ([self.trainee.pk], [self.trainee.pk]))
        self.assertEqual(set(own[1]), internships)

    def test_every_organization_of_the_internships_before_the_trainee(self):
        elsewhere = make_offer(self.other_host_organization)
        past = self.internship("COMPLETED")
        other = self.internship("REJECTED", offer=elsewhere, rejected_by="HOST")
        waiting = self.internship("PENDING_HOST")
        self.assert_order(
            self.erase(),
            {self.host_organization.pk, self.other_host_organization.pk},
            {past.pk, other.pk, waiting.pk},
        )

    def test_without_internships_no_organization_is_taken(self):
        self.assert_order(self.erase(), set(), set())
        self.assertFalse(User.objects.filter(pk=self.trainee.pk).exists())
