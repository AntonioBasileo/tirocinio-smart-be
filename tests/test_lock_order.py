"""The order in which the rows are locked (services/trainee.py): administrators, host organization,
offer, any other user, trainee profile, internship.

SQLite locks no rows, so a deadlock cannot happen here: what is observed is the order of the
locking queries.
"""

from sqlalchemy import update

from tests.orm import before_lock, locks, rows
from tests.world import WorldTestCase, make_offer
from tirocinio_smart.models import (
    HostOrganization,
    Internship,
    Offer,
    TraineeProfile,
    User,
)

# The objects already loaded do not learn of it, as with a change of another transaction.
UNSEEN = {"synchronize_session": False}


class RequestLockTests(WorldTestCase):
    def request(self, status=201):
        body = {"offerId": str(self.offer.id)}
        return self.ok(self.trainee, "POST", "/api/internships", body, status)

    def test_organization_and_offer_before_the_promoter_tutor_and_the_profile(self):
        self.bearer(self.trainee)
        with locks() as found:
            self.request()
        self.assertEqual(
            [(model, ids) for model, ids, _ in found],
            [
                (HostOrganization, [self.host_organization.pk]),
                (Offer, [self.offer.pk]),
                (User, [self.promoter_tutor.pk]),
                (TraineeProfile, [self.trainee.pk]),
            ],
        )

    def meanwhile(self, change):
        """`change` happens after the first read of the profile and before any lock."""
        done = []

        self.bearer(self.trainee)
        with before_lock(HostOrganization, lambda session: done.append(change(session))):
            answer = self.request(409)
        self.assertEqual(len(done), 1)
        self.assertFalse(rows(Internship).exists())
        return answer["code"]

    def deactivate_the_promoter_tutor(self, session):
        tutor = update(User).where(User.id == self.promoter_tutor.pk)
        session.execute(tutor.values(status="DISABLED"), execution_options=UNSEEN)

    def test_the_promoter_tutor_deactivated_meanwhile(self):
        code = self.meanwhile(self.deactivate_the_promoter_tutor)
        self.assertEqual(code, "PROMOTER_TUTOR_REQUIRED")

    def test_the_promoter_tutor_changed_meanwhile(self):
        code = self.meanwhile(
            lambda session: session.execute(
                update(TraineeProfile)
                .where(TraineeProfile.user_id == self.trainee.pk)
                .values(promoter_tutor_id=self.other_promoter_tutor.pk),
                execution_options=UNSEEN,
            )
        )
        self.assertEqual(code, "PROMOTER_TUTOR_REQUIRED")

    def test_the_offer_is_checked_before_the_promoter_tutor(self):
        def both(session):
            self.deactivate_the_promoter_tutor(session)
            offer = update(Offer).where(Offer.id == self.offer.pk)
            session.execute(offer.values(status="CLOSED"), execution_options=UNSEEN)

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
        self.assertEqual((set(locked[1]), locked[2]), (organizations, ("id",)))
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
        self.assertFalse(rows(User).filter(pk=self.trainee.pk).exists())
