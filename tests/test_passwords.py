"""Temporary passwords: no access until replaced, first access, new one from the administrator,
secrecy, and the passwords set from the server."""

import hashlib
import json
import logging
import secrets
from datetime import timedelta
from unittest import mock
from urllib.parse import urlsplit

from sqlalchemy import update
from sqlalchemy.orm import load_only

from api.auth import COOKIE
from config import settings
from tests.browser import Browser
from tests.orm import rows
from tests.support import (
    PASSWORD,
    db,
    frozen_at,
    later,
    make_user,
    pkce_pair,
    run_command,
    save,
)
from tests.test_sign_in import without_waiting
from tests.world import WorldTestCase, database_rows, give_temporary_password
from tirocinio_smart import clock, passwords
from tirocinio_smart.db import new_session
from tirocinio_smart.models import LoginSession, LoginThrottle, Role, User
from tirocinio_smart.services.common import accounts, temporary_passwords

FIRST = "/api/auth/first-password"
NEW = "a brand new passphrase 42"
OTHER = "another brand new passphrase 43"


class PasswordTestCase(WorldTestCase):
    def first(self, temporary, new=NEW, email=None, browser=None, **headers):
        body = {
            "email": email or self.trainee.email,
            "temporaryPassword": temporary,
            "newPassword": new,
        }
        return (browser or Browser()).post(FIRST, json.dumps(body), headers=headers)

    def login(self, password, email=None, browser=None):
        return (browser or Browser()).sign_in(email or self.trainee.email, password)

    def reset(self, user=None):
        path = f"/api/users/{(user or self.trainee).id}/temporary-password"
        return self.ok(self.admin, "POST", path)

    def stored(self, user=None):
        return rows(User).get(pk=(user or self.trainee).pk)

    def assert_no_access(self, response):
        self.assertEqual(list(response.cookies), [])
        self.assertNotIn(b"token", response.content.lower())


class TemporarySignInTests(PasswordTestCase):
    def test_no_cookie_code_nor_token(self):
        temporary = give_temporary_password(self.trainee)
        browser = Browser()
        response = self.login(temporary, browser=browser)
        self.assert_problem(response, 403, "PASSWORD_CHANGE_REQUIRED")
        self.assert_no_access(response)
        self.assertFalse(rows(LoginSession).filter(user=self.trainee).exists())
        location = self.authorize(pkce_pair()[1], browser=browser)["Location"]
        self.assertEqual(urlsplit(location).path, "/accedi")

    def test_who_does_not_know_the_password_learns_nothing(self):
        give_temporary_password(self.trainee)
        for password in ("wrong", PASSWORD):
            with self.subTest(password=password[:5]):
                self.assert_problem(self.login(password), 401, "INVALID_CREDENTIALS")
        with later(days=8):
            self.assert_problem(self.login("wrong"), 401, "INVALID_CREDENTIALS")
            self.assert_problem(self.first("wrong"), 401, "INVALID_CREDENTIALS")

    def test_the_flag_alone_closes_every_access(self):
        """Also with cookie, code and tokens that no sign-out has removed."""
        browser = Browser()
        tokens = self.tokens_for(self.trainee, browser)
        code = self.code_from_session(browser)
        rows(User).filter(pk=self.trainee.pk).update(
            temporary_password_expires_at=clock.now() + timedelta(days=1)
        )
        self.assertEqual(self.get_me(tokens["access_token"]).status_code, 401)
        self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 400)
        self.assertEqual(self.exchange(*code).status_code, 400)
        location = self.authorize(pkce_pair()[1], browser=browser)["Location"]
        self.assertEqual(urlsplit(location).path, "/accedi")

    def test_the_upgrade_of_the_hash_does_not_make_it_final(self):
        give_temporary_password(self.trainee)
        expires = self.stored().temporary_password_expires_at
        rows(User).filter(pk=self.trainee.pk).update(password=passwords.hash_password(PASSWORD))
        with mock.patch.object(settings, "PASSWORD_ITERATIONS", 2):  # Made with fewer.
            self.assert_problem(self.login(PASSWORD), 403, "PASSWORD_CHANGE_REQUIRED")
        stored = self.stored()
        self.assertEqual(stored.temporary_password_expires_at, expires)
        self.assertTrue(stored.password.startswith("pbkdf2_sha256$2$"), stored.password[:20])

    def other_instance(self, user, *options):
        """The user as read by another session, which does not see what happens afterwards."""
        session = new_session()
        self.addCleanup(session.close)
        found = session.get(User, user.pk, options=options)
        session.commit()
        return session, found

    def test_an_old_instance_saved_does_not_cancel_the_expiry(self):
        session, stale = self.other_instance(self.trainee)
        temporary = give_temporary_password(self.stored())
        expires = self.stored().temporary_password_expires_at
        stale.first_name = "Marione"
        session.commit()
        self.assertEqual(self.stored().temporary_password_expires_at, expires)
        session, old = self.other_instance(self.trainee)  # Read while temporary.
        chosen = self.stored()
        chosen.set_password(temporary)
        save(chosen)
        old.last_name = "Rossini"
        session.commit()
        self.assertIsNone(self.stored().temporary_password_expires_at)


class FirstPasswordTests(PasswordTestCase):
    def setUp(self):
        super().setUp()
        self.temporary = give_temporary_password(self.trainee)

    def assert_temporary_still(self):
        self.assert_problem(self.login(self.temporary), 403, "PASSWORD_CHANGE_REQUIRED")

    def test_chosen_once_it_signs_in(self):
        browser = Browser()
        response = self.first(self.temporary, browser=browser)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["email"], self.trainee.email)
        self.assertEqual(list(response.cookies), [COOKIE])
        self.assertFalse(self.stored().must_change_password)
        self.assertEqual(self.exchange(*self.code_from_session(browser)).status_code, 200)
        self.assertEqual(self.login(NEW).status_code, 200)
        self.assert_problem(self.login(self.temporary), 401, "INVALID_CREDENTIALS")

    def test_the_temporary_one_cannot_be_used_twice(self):
        self.assertEqual(self.first(self.temporary).status_code, 200)
        response = self.first(self.temporary, OTHER)
        self.assert_problem(response, 401, "INVALID_CREDENTIALS")
        response = self.first(NEW, OTHER)
        self.assert_problem(response, 409, "PASSWORD_ALREADY_CHOSEN")
        self.assert_no_access(response)
        self.assertEqual(self.login(NEW).status_code, 200)

    def test_it_expires_after_seven_days(self):
        expires = self.stored().temporary_password_expires_at
        self.assertAlmostEqual(expires - clock.now(), timedelta(days=7), delta=timedelta(minutes=1))
        with frozen_at(expires):
            for response in (self.login(self.temporary), self.first(self.temporary)):
                self.assert_problem(response, 403, "TEMPORARY_PASSWORD_EXPIRED")
                self.assert_no_access(response)
        with frozen_at(expires - timedelta(seconds=1)):
            self.assertEqual(self.first(self.temporary).status_code, 200)

    def test_refused_new_passwords(self):
        for new, code in (
            (self.temporary, "PASSWORD_UNCHANGED"),
            ("Zq9!x2", "PASSWORD_TOO_SHORT"),
            ("password123", "PASSWORD_TOO_COMMON"),
        ):
            with self.subTest(code=code):
                response = self.first(self.temporary, new)
                self.assert_problem(response, 422, "VALIDATION_ERROR")
                self.assertIn({"field": "newPassword", "code": code}, response.json()["errors"])
                self.assertNotIn(new.encode(), response.content)
                self.assert_no_access(response)
        self.assert_problem(self.first(self.temporary, "Zq9!" * 33), 422, "VALIDATION_ERROR")
        self.assert_temporary_still()
        self.assertEqual(self.first(self.temporary, "Zq9!" * 32).status_code, 200)

    def test_unknown_wrong_and_deactivated_answer_alike_with_the_same_work(self):
        make_user("off@ente.test", Role.PROMOTER_TUTOR, status="DISABLED")
        answers, work = [], []
        real = passwords._derive
        for email, password in (
            (self.trainee.email, "wrong"),
            ("nobody@studenti.ente.test", self.temporary),
            ("off@ente.test", PASSWORD),
            ("not an email", "x"),
        ):
            with mock.patch.object(passwords, "_derive", side_effect=real) as encode:
                response = self.first(password, email=email)
            self.assert_problem(response, 401, "INVALID_CREDENTIALS")
            answers.append((response.content, dict(response.headers)))
            work.append(encode.call_count)
        self.assertEqual(answers, [answers[0]] * 4)
        self.assertEqual(work, [1] * 4)

    def test_body_origin_and_content_type(self):
        self.assert_problem(self.first(self.temporary, origin=None), 403, "CSRF_FAILED")
        response = self.first(self.temporary, origin="https://evil.example.test")
        self.assert_problem(response, 403, "CSRF_FAILED")
        response = Browser().post(FIRST, "{}", "text/plain")
        self.assert_problem(response, 415, "UNSUPPORTED_MEDIA_TYPE")
        for body in ({}, {"email": self.trainee.email, "password": NEW}):
            with self.subTest(body=body):
                response = Browser().post(FIRST, json.dumps(body))
                self.assert_problem(response, 422, "VALIDATION_ERROR")
        self.assert_temporary_still()

    def test_five_attempts_shared_with_the_sign_in(self):
        for _ in range(3):
            self.assert_problem(self.login("wrong"), 401, "INVALID_CREDENTIALS")
        for _ in range(2):
            self.assert_problem(self.first("wrong"), 401, "INVALID_CREDENTIALS")
        for response in (self.first(self.temporary), self.login(self.temporary)):
            self.assert_problem(response, 429, "TOO_MANY_REQUESTS")
            self.assertEqual(response["Retry-After"], "900")
        self.assertEqual(self.first(self.temporary, browser=Browser("192.0.2.7")).status_code, 200)

    def test_attempts_per_address_over_all_accounts(self):
        with mock.patch.object(accounts, "MAX_ADDRESS_ATTEMPTS", 2):
            for index in range(2):
                response = self.first("wrong", email=f"x{index}@ente.test")
                self.assert_problem(response, 401, "INVALID_CREDENTIALS")
            self.assert_problem(self.first(self.temporary), 429, "TOO_MANY_REQUESTS")

    def test_an_account_tried_from_everywhere_is_slowed_down(self):
        patcher, sleep = without_waiting()
        with patcher:
            for n in range(12):
                self.first("wrong", browser=Browser(f"198.51.100.{n}"))
            self.assertEqual(sleep.await_args.args[0], 0.5)

    def meanwhile(self, change):
        """Runs `change` after the password has been checked and before the row is locked."""
        real = accounts.check_password
        done = []

        def check(*args):
            found = real(*args)
            if not done:
                done.append(True)
                change()
            return found

        with mock.patch.object(accounts, "check_password", side_effect=check):
            response = self.first(self.temporary, OTHER)
        self.assertEqual(done, [True])
        self.assert_problem(response, 401, "INVALID_CREDENTIALS")
        self.assert_no_access(response)

    def test_a_twin_request_wins(self):
        self.meanwhile(
            lambda: temporary_passwords.choose(
                db(), self.trainee.email, self.temporary, NEW, "192.0.2.9"
            )
        )
        self.assertTrue(self.stored().check_password(NEW))

    def test_another_temporary_password_meanwhile(self):
        given = []
        self.meanwhile(lambda: given.append(give_temporary_password(self.stored())))
        self.assertTrue(self.stored().check_password(given[0]))
        self.assertTrue(self.stored().must_change_password)

    def test_a_deactivation_meanwhile(self):
        self.meanwhile(
            lambda: rows(User).filter(pk=self.trainee.pk).update(status=User.Status.DISABLED)
        )
        self.assertTrue(self.stored().check_password(self.temporary))


class NewTemporaryPasswordTests(PasswordTestCase):
    def test_every_access_ends_and_the_old_password_is_refused(self):
        for user in (self.trainee, self.promoter_tutor, self.host_tutor):
            with self.subTest(role=user.role):
                browser = Browser()
                tokens = self.tokens_for(user, browser)
                code = self.code_from_session(browser)
                made = self.reset(user)
                self.assertEqual(made["user"]["id"], str(user.id))
                self.assertTrue(made["user"]["mustChangePassword"])
                self.assert_problem(self.login(PASSWORD, user.email), 401, "INVALID_CREDENTIALS")
                self.assertEqual(self.get_me(tokens["access_token"]).status_code, 401)
                self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 400)
                self.assertEqual(self.exchange(*code).status_code, 400)
                location = self.authorize(pkce_pair()[1], browser=browser)["Location"]
                self.assertEqual(urlsplit(location).path, "/accedi")
                self.assertFalse(rows(LoginSession).filter(user=user).exists())
                response = self.first(made["temporaryPassword"], email=user.email)
                self.assertEqual(response.status_code, 200, response.content)

    def test_another_administrator_too(self):
        second = make_user("admin2@ente.test", Role.ADMIN)
        self.assertTrue(self.reset(second)["user"]["mustChangePassword"])

    def test_a_new_one_replaces_the_previous_one(self):
        first = self.reset()["temporaryPassword"]
        second = self.reset()["temporaryPassword"]
        self.assert_problem(self.first(first), 401, "INVALID_CREDENTIALS")
        self.assertEqual(self.first(second).status_code, 200)

    def test_refused_for_oneself_and_the_deactivated(self):
        off = make_user("off@ente.test", Role.PROMOTER_TUTOR, status="DISABLED")
        for user, code in ((self.admin, "CANNOT_RESET_SELF"), (off, "USER_DEACTIVATED")):
            with self.subTest(code=code):
                before = self.stored(user).password
                path = f"/api/users/{user.id}/temporary-password"
                self.refused(self.admin, "POST", path, 409, code)
                self.assertEqual(self.stored(user).password, before)

    def test_only_the_administrator(self):
        path = f"/api/users/{self.other_trainee.id}/temporary-password"
        for user in (self.trainee, self.promoter_tutor, self.host_tutor):
            self.refused(user, "POST", path, 403, "FORBIDDEN")
        self.assertFalse(self.stored(self.other_trainee).must_change_password)

    def test_who_was_slowed_down_or_locked_out_of_the_change_can_go_on(self):
        for n in range(12):
            self.login("wrong", browser=Browser(f"198.51.100.{n}"))
        self.assertGreater(accounts.login_delay(db(), self.trainee.email), 0)
        self.reset()
        self.assertEqual(accounts.login_delay(db(), self.trainee.email), 0)

    def test_who_was_refused_for_too_many_attempts_uses_the_new_one_at_once(self):
        """What temporary_passwords is given for: a forgotten password, often tried too much."""
        self.bearer(self.admin)
        for _ in range(5):
            self.login("wrong")
        self.assert_problem(self.login(PASSWORD), 429, "TOO_MANY_REQUESTS")
        temporary = self.reset()["temporaryPassword"]
        response = self.first(temporary)
        self.assertEqual(response.status_code, 200, response.content)


class UnlockTests(PasswordTestCase):
    """A new temporary password forgets the attempts on the account, from every network. Only the
    administrator can do it, and the limit of an address over all the accounts stays."""

    NETWORKS = ("198.51.100.1", "203.0.113.2", "2001:db8:1:2::3")

    def setUp(self):
        super().setUp()
        self.bearer(self.admin)  # Before any limit is reached.
        patcher, _sleep = without_waiting()  # The delay of a much tried account.
        patcher.start()
        self.addCleanup(patcher.stop)

    def lock(self, user, networks=NETWORKS):
        for address in networks:
            for _ in range(5):
                response = self.login("wrong", user.email, Browser(address))
                self.assert_problem(response, 401, "INVALID_CREDENTIALS")
            self.assert_locked(user, PASSWORD, (address,))

    def assert_locked(self, user, password=PASSWORD, networks=NETWORKS):
        for address in networks:
            response = self.login(password, user.email, Browser(address))
            self.assert_problem(response, 429, "TOO_MANY_REQUESTS")

    def change(self, headers, current):
        body = json.dumps({"currentPassword": current, "newPassword": OTHER})
        headers = headers | {"content-type": "application/json"}
        return Browser().request("POST", "/api/me/password", body.encode(), headers)

    def lock_the_change(self, user):
        headers = self.bearer(user)
        for _ in range(5):
            self.assert_problem(self.change(headers, "wrong"), 422, "WRONG_PASSWORD")
        self.assert_problem(self.change(headers, PASSWORD), 429, "TOO_MANY_REQUESTS")

    def assert_unlocked(self, temporary):
        for address in self.NETWORKS:
            response = self.login(temporary, browser=Browser(address))
            self.assert_problem(response, 403, "PASSWORD_CHANGE_REQUIRED")
        self.assertEqual(accounts.login_delay(db(), self.trainee.email), 0)
        browser = Browser(self.NETWORKS[0])
        self.assertEqual(self.first(temporary, browser=browser).status_code, 200)
        tokens = self.exchange(*self.code_from_session(browser)).json()
        headers = {"authorization": f"Bearer {tokens['access_token']}"}
        response = self.change(headers, NEW)  # The counter of the change went too.
        self.assertEqual(response.status_code, 204, response.content)

    def test_a_reset_from_every_network_and_the_change_of_password(self):
        self.lock_the_change(self.trainee)
        self.lock(self.trainee)
        self.assert_unlocked(self.reset()["temporaryPassword"])

    def test_a_reactivation_too(self):
        self.lock_the_change(self.trainee)
        self.lock(self.trainee)
        rows(User).filter(pk=self.trainee.pk).update(status=User.Status.DISABLED)
        path = f"/api/users/{self.trainee.id}/reactivate"
        self.assert_unlocked(self.ok(self.admin, "POST", path)["temporaryPassword"])

    def test_another_account_locked_from_the_same_networks_stays_locked(self):
        self.lock(self.trainee)
        self.lock(self.other_trainee)
        self.lock_the_change(self.promoter_tutor)
        self.reset()
        self.assert_locked(self.other_trainee)
        self.assert_problem(
            self.change(self.bearer(self.promoter_tutor), PASSWORD), 429, "TOO_MANY_REQUESTS"
        )

    def test_the_limit_of_the_address_stays(self):
        address = "198.51.100.9"
        with mock.patch.object(accounts, "MAX_ADDRESS_ATTEMPTS", 5):
            self.lock(self.trainee, (address,))
            temporary = self.reset()["temporaryPassword"]
            response = self.first(temporary, browser=Browser(address))
            self.assert_problem(response, 429, "TOO_MANY_REQUESTS")
            self.assertEqual(self.first(temporary, browser=Browser("192.0.2.77")).status_code, 200)

    def test_nobody_else_can_forget_the_attempts(self):
        self.lock(self.trainee)
        path = f"/api/users/{self.trainee.id}/temporary-password"
        for user in (self.other_trainee, self.promoter_tutor, self.host_tutor):
            self.refused(user, "POST", path, 403, "FORBIDDEN")
        self.assert_problem(self.call(None, "POST", path), 401, "UNAUTHENTICATED")
        # Successes elsewhere, of the same account and of another one, unlock nothing.
        for email in (self.trainee.email, self.other_trainee.email):
            self.assertEqual(self.login(PASSWORD, email, Browser("192.0.2.88")).status_code, 200)
        self.assert_locked(self.trainee)

    def test_a_refused_or_undone_reset_unlocks_nothing(self):
        self.lock(self.trainee)
        with (
            mock.patch("tirocinio_smart.services.admin.managed_users", side_effect=RuntimeError),
            self.assertLogs("api.main", "ERROR"),
        ):
            path = f"/api/users/{self.trainee.id}/temporary-password"
            self.ok(self.admin, "POST", path, status=500)
        self.assert_locked(self.trainee)

    def test_no_public_endpoint_gives_more_than_five_attempts(self):
        temporary = give_temporary_password(self.trainee)
        for attempt, ip in ((self.login, "192.0.2.21"), (self.first, "192.0.2.22")):
            with self.subTest(endpoint=attempt.__name__):
                address = Browser(ip)
                codes = [attempt("wrong", browser=address).status_code for _ in range(8)]
                self.assertEqual(codes, [401] * 5 + [429] * 3)
                for response in (
                    self.login(temporary, browser=address),
                    self.first(temporary, browser=address),
                ):
                    self.assert_problem(response, 429, "TOO_MANY_REQUESTS")

    def test_an_erased_trainee_leaves_no_counter(self):
        self.lock_the_change(self.trainee)
        self.lock(self.trainee)
        before = set(rows(LoginThrottle).exclude(account="").values_list("key", flat=True))
        self.assertEqual(len(before), len(self.NETWORKS) + 1)
        self.login("wrong", self.other_trainee.email)
        kept = set(rows(LoginThrottle).values_list("key", flat=True)) - before

        path = f"/api/users/{self.trainee.id}/erase"
        self.ok(self.admin, "POST", path, {"confirmEmail": self.trainee.email}, 204)

        # Left: the counters of the addresses and those of the other account. The one that only
        # measures the delay of the erased account is gone too.
        left = set(rows(LoginThrottle).values_list("key", flat=True))
        self.assertEqual(left & before, set())
        self.assertLessEqual(left, kept)
        digest = hashlib.sha256(f"user:{self.trainee.pk}".encode()).hexdigest()
        self.assertFalse(rows(LoginThrottle).filter(key=digest).exists())
        self.assertFalse(rows(LoginThrottle).filter(account=digest).exists())


class SaveOfAnOldInstanceTests(PasswordTestCase):
    """Saving an object read earlier must not put back a password that somebody else replaced."""

    other_instance = TemporarySignInTests.other_instance

    def assert_kept(self, temporary):
        self.assertTrue(self.stored().check_password(temporary))
        self.assertTrue(self.stored().must_change_password)
        self.assert_problem(self.login(PASSWORD), 401, "INVALID_CREDENTIALS")

    def test_read_before_a_reset(self):
        partial = load_only(User.email, User.status)
        for how, options in (("whole", ()), ("only", (partial,))):
            with self.subTest(how=how):
                rows(User).filter(pk=self.trainee.pk).update(
                    password=self.trainee.password, temporary_password_expires_at=None
                )
                session, stale = self.other_instance(self.trainee, *options)
                temporary = give_temporary_password(self.stored())
                stale.first_name = "Marione"
                session.commit()
                self.assert_kept(temporary)

    def test_saved_twice(self):
        session, stale = self.other_instance(self.trainee)
        stale.set_password(OTHER)
        session.commit()
        temporary = give_temporary_password(self.stored())
        session.add(stale)
        session.commit()
        self.assert_kept(temporary)

    def test_read_again_with_refresh_before_a_reset(self):
        session, stale = self.other_instance(self.trainee)
        other = self.stored()
        other.set_password(OTHER)
        save(other)
        session.refresh(stale)
        session.commit()
        temporary = give_temporary_password(self.stored())
        session.commit()
        self.assertTrue(self.stored().check_password(temporary))
        self.assert_problem(self.login(OTHER), 401, "INVALID_CREDENTIALS")

    def test_what_the_instance_changes_is_still_saved(self):
        def set_password(user):
            user.set_password(OTHER)

        def assign(user):
            user.password = passwords.hash_password(OTHER)

        def unusable(user):
            user.set_password(None)

        for change, check in (
            (set_password, lambda user: user.check_password(OTHER)),
            (assign, lambda user: user.check_password(OTHER)),
            (unusable, lambda user: user.password == passwords.UNUSABLE),
        ):
            with self.subTest(change=change.__name__):
                session, user = self.other_instance(make_user(f"{secrets.token_hex(4)}@ente.test"))
                change(user)
                session.commit()
                self.assertTrue(check(rows(User).get(pk=user.pk)))

    def test_the_upgrade_of_the_hash_at_sign_in(self):
        """A hash made with fewer iterations than today's is made again when its owner signs in."""
        before = self.stored().password
        with mock.patch.object(settings, "PASSWORD_ITERATIONS", 2):
            browser = Browser()
            self.assertEqual(self.login(PASSWORD, browser=browser).status_code, 200)
            upgraded = self.stored().password
            self.assertNotEqual(upgraded, before)
            self.assertTrue(upgraded.startswith("pbkdf2_sha256$2$"), upgraded[:20])
            self.assertEqual(self.login(PASSWORD).status_code, 200)
            self.assertEqual(self.exchange(*self.code_from_session(browser)).status_code, 200)


class HashUpgradeTests(PasswordTestCase):
    """The hash made again at sign-in, when the cost has been raised since."""

    def costing(self, iterations):
        return mock.patch.object(settings, "PASSWORD_ITERATIONS", iterations)

    def set_cost(self, iterations, password=PASSWORD):
        with self.costing(iterations):
            encoded = passwords.hash_password(password)
        rows(User).filter(pk=self.trainee.pk).update(password=encoded)
        return self.stored().password

    def test_equal_or_greater_iterations_are_left_as_they_are(self):
        for stored in (3, 4):
            with self.subTest(stored=stored):
                before = self.set_cost(stored)
                with self.costing(3):
                    self.assertEqual(self.login(PASSWORD).status_code, 200)
                self.assertEqual(self.stored().password, before)

    def test_a_wrong_password_and_a_deactivated_account_change_nothing(self):
        before = self.set_cost(1)
        with self.costing(2):
            self.assert_problem(self.login("wrong"), 401, "INVALID_CREDENTIALS")
            rows(User).filter(pk=self.trainee.pk).update(status=User.Status.DISABLED)
            self.assert_problem(self.login(PASSWORD), 401, "INVALID_CREDENTIALS")
        self.assertEqual(self.stored().password, before)

    def test_the_epoch_and_the_sign_ins_stay(self):
        browser = Browser()
        tokens = self.tokens_for(self.trainee, browser)
        code = self.code_from_session(browser)
        epoch = self.stored().session_epoch
        with self.costing(2):
            self.assertEqual(self.login(PASSWORD).status_code, 200)
            self.assertTrue(self.stored().password.startswith("pbkdf2_sha256$2$"))
            self.assertEqual(self.stored().session_epoch, epoch)
            self.assertEqual(self.get_me(tokens["access_token"]).status_code, 200)
            self.assertEqual(self.refresh(tokens["refresh_token"]).status_code, 200)
            self.assertEqual(self.exchange(*code).status_code, 200)
            self.assertEqual(self.exchange(*self.code_from_session(browser)).status_code, 200)

    def changed_before_the_upgrade(self, values):
        """Somebody else writes the user after the password has been verified and before the new
        hash is saved. On the session of the request: SQLite has one writer."""
        real = accounts._upgrade_hash
        done = []

        def change_then_upgrade(session, user, password):
            done.append(True)
            statement = update(User).where(User.id == user.id)
            statement = statement.values(session_epoch=User.session_epoch + 1, **values)
            session.execute(statement.execution_options(synchronize_session=False))
            session.commit()
            real(session, user, password)

        patcher = mock.patch.object(accounts, "_upgrade_hash", change_then_upgrade)
        patcher.start()
        self.addCleanup(patcher.stop)
        return done

    def assert_no_sign_in(self, response, browser):
        """Refused, or a cookie that opens nothing."""
        if response.status_code == 200:
            location = self.authorize(pkce_pair()[1], browser=browser)["Location"]
            self.assertEqual(urlsplit(location).path, "/accedi", "signed in with the old one")

    def test_a_password_changed_meanwhile_is_not_overwritten(self):
        self.set_cost(1)
        new = passwords.hash_password(OTHER)
        done = self.changed_before_the_upgrade({"password": new})
        browser = Browser()
        with self.costing(2):
            response = self.login(PASSWORD, browser=browser)
        self.assertEqual(done, [True])
        self.assertEqual(self.stored().password, new)
        self.assert_no_sign_in(response, browser)

    def test_a_new_temporary_password_meanwhile_is_not_replaced_by_the_old_owner(self):
        """The same with `first-password`, which overwrites the password it was given."""
        temporary = give_temporary_password(self.trainee)
        self.set_cost(1, temporary)
        rows(User).filter(pk=self.trainee.pk).update(
            temporary_password_expires_at=clock.now() + timedelta(days=1)
        )
        newer = passwords.hash_password(OTHER)
        done = self.changed_before_the_upgrade({"password": newer})
        with self.costing(2):
            response = self.first(temporary)
        self.assertEqual(done, [True])
        self.assertEqual(self.stored().password, newer)
        self.assert_problem(response, 401, "INVALID_CREDENTIALS")


class SecrecyTests(PasswordTestCase):
    def assert_nowhere(self, password, *texts):
        for text in (*texts, str(database_rows())):
            self.assertNotIn(password, text)

    def test_not_in_logs_notifications_database_nor_later_answers(self):
        self.bearer(self.admin)
        with self.assertLogs(level="DEBUG") as logs:
            temporary = self.reset()["temporaryPassword"]
            self.assert_problem(self.login(temporary), 403, "PASSWORD_CHANGE_REQUIRED")
            self.assert_problem(self.first(temporary, "x"), 422, "VALIDATION_ERROR")
            listed = self.call(self.admin, "GET", "/api/users?size=100")
            browser = Browser()
            chosen = self.first(temporary, browser=browser)
            self.assertEqual(chosen.status_code, 200)
            tokens = self.exchange(*self.code_from_session(browser)).json()
            headers = {"authorization": f"Bearer {tokens['access_token']}"}
            seen = Browser().get("/api/notifications", headers)
            me = Browser().get("/api/me", headers)
        self.assertIn(b"PASSWORD_RESET_BY_ADMIN", seen.content)
        self.assert_nowhere(
            temporary,
            "\n".join(logs.output),
            *(r.content.decode() for r in (listed, chosen, seen, me)),
        )

    def test_not_in_the_errors_that_follow_its_generation(self):
        self.bearer(self.admin)
        given = []
        real = temporary_passwords.issue

        def issue(session, user):
            given.append(real(session, user))
            return given[-1]

        with (
            mock.patch.object(temporary_passwords, "issue", side_effect=issue),
            mock.patch("tirocinio_smart.services.admin.reset_attempts", side_effect=RuntimeError),
            self.assertLogs(level="DEBUG") as logs,
        ):
            path = f"/api/users/{self.trainee.id}/temporary-password"
            response = self.call(self.admin, "POST", path)
        self.assertEqual(response.status_code, 500)
        formatter = logging.Formatter()
        text = "\n".join(formatter.format(record) for record in logs.records)
        self.assertNotIn(given[0].password, text + response.content.decode())
        self.assertNotIn(given[0].password, repr(given[0]))


class ServerPasswordTests(PasswordTestCase):
    """The way out of the last administrator: a password set on the server is not temporary."""

    def test_changepassword(self):
        temporary = give_temporary_password(self.admin)
        run_command("changepassword", self.admin.email, passwords=[NEW, NEW])
        self.assertFalse(self.stored(self.admin).must_change_password)
        self.assertEqual(self.login(NEW, self.admin.email).status_code, 200)
        self.assertEqual(self.login(temporary, self.admin.email).status_code, 401)

    def test_createsuperuser(self):
        password = secrets.token_urlsafe(16)
        answers = ["root@ente.test", "A", "B"]
        run_command("createsuperuser", answers=answers, passwords=[password, password])
        user = rows(User).get(email="root@ente.test")
        self.assertEqual((user.role, user.must_change_password), (Role.ADMIN, False))
        self.assertEqual(self.login(password, user.email).status_code, 200)
