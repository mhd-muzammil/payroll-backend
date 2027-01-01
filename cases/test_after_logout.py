"""After Logout the engineer's phone is their own again.

A phone the Logout did not reach went on taking positions and sending them: the
app had been opened with no signal, or it was closed and the Logout was made in
a browser. On 31 Dec 2026 one sent its position every minute for two hours after
its Logout, and the board showed where its owner went.

The app stops the phone itself now. This is the other half, on the server: what
was taken more than five minutes after the Logout is not kept, Logout ends the
duty by itself instead of waiting for the app to ask, and the app cannot by
itself reopen a day that is over -- only a Check In does.

What must not change is everything before the Logout. A fix taken on duty is
kept however late it arrives, and so is every fix there is any doubt about: the
phone lets go of what it has sent, so one turned away wrongly is gone for good.
"""
import datetime
from decimal import Decimal
from unittest import mock

from django.db import DatabaseError
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from attendance.models import Attendance
from authentication.models import User
from cases.models import DutySession, LocationPing, PhoneEvent
from employees.models import Employee


def minutes(count):
    return datetime.timedelta(minutes=count)


class AfterLogoutCase(TestCase):
    """Six in the evening, whatever the clock says while the tests run."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="home-time", password="x", role="employee")
        cls.engineer = Employee.objects.create(
            user=cls.user,
            employee_name="Evening Engineer",
            email="home-time@example.com",
            role="Field Engineer",
            department="Service",
            branch="Chennai",
            salary=Decimal("20000"),
            flexible_location=True,
        )

    def setUp(self):
        self.now = timezone.make_aware(
            datetime.datetime.combine(timezone.localdate(), datetime.time(18, 0))
        )
        clock = mock.patch("django.utils.timezone.now", side_effect=lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.phone = APIClient()
        self.phone.force_authenticate(self.user)
        self.phone.credentials(HTTP_X_PAYROLL_CLIENT="app")

    def ago(self, count):
        return self.now - minutes(count)

    def duty(self, began, ended=None, engineer=None, auto_closed=False):
        """A duty from `began` to `ended`, in minutes before now."""
        return DutySession.objects.create(
            engineer=engineer or self.engineer,
            started_at=self.ago(began),
            ended_at=None if ended is None else self.ago(ended),
            auto_closed=auto_closed,
        )

    def fix(self, key, taken, latitude=13.05):
        return {
            "latitude": latitude,
            "longitude": 80.21,
            "accuracy": 8,
            "client_key": key,
            "timestamp": taken.isoformat(),
        }

    def batch(self, *fixes):
        answer = self.phone.post(
            "/api/tracking/ping/batch/", {"pings": list(fixes)}, format="json"
        )
        self.assertEqual(answer.status_code, 201, answer.data)
        return answer.data

    def single(self, key, taken):
        return self.phone.post("/api/tracking/ping/", self.fix(key, taken), format="json")

    def kept(self):
        return set(LocationPing.objects.values_list("client_key", flat=True))

    def login(self, began=500):
        return Attendance.objects.create(
            employee=self.engineer, employee_name="Evening Engineer", role="Field Engineer",
            department="Service", salary=Decimal("20000"), intime=self.ago(began), status="Present",
        )

    def logout(self):
        return self.phone.post(
            "/api/attendance/check_out/", {"latitude": 13.05, "longitude": 80.21}, format="json"
        )


class TakenAfterTheLogoutTests(AfterLogoutCase):
    def test_a_position_taken_after_the_logout_is_not_kept(self):
        self.duty(500, 30)
        answer = self.batch(self.fix("home", self.ago(10)))
        self.assertEqual(
            answer, {"stored": 0, "duplicates": 0, "rejected": [], "after_logout": 1}
        )
        single = self.single("home-too", self.ago(9))
        self.assertEqual(single.status_code, 200, single.data)
        self.assertEqual(self.kept(), set())

    def test_the_phone_is_told_to_let_go_of_it(self):
        """The app keeps, and sends again, whatever an answer without `stored`
        did not take, and whatever was refused as "in the future"."""
        self.duty(500, 30)
        answer = self.batch(self.fix("home", self.ago(10)))
        self.assertIn("stored", answer)
        self.assertEqual(answer["rejected"], [])

    def test_one_taken_on_duty_is_kept_however_late_it_comes(self):
        """No signal from four o'clock, Logout at half past five, and the
        signal back at six."""
        self.duty(500, 30)
        answer = self.batch(
            self.fix("four", self.ago(120)),
            self.fix("five", self.ago(60)),
            self.fix("at-the-logout", self.ago(30)),
            self.fix("going-home", self.ago(20)),
            self.fix("home", self.ago(5)),
        )
        self.assertEqual(answer["stored"], 3)
        self.assertEqual(answer["after_logout"], 2)
        self.assertEqual(self.kept(), {"four", "five", "at-the-logout"})
        self.assertEqual(self.single("three", self.ago(180)).status_code, 201)
        self.assertIn("three", self.kept())

    def test_a_clock_five_minutes_fast_loses_nothing(self):
        """As far past the Logout as the kilometres reach (km_rule)."""
        self.duty(500, 30)
        edge = self.ago(30) + minutes(5)
        self.batch(
            self.fix("edge", edge),
            self.fix("past-it", edge + datetime.timedelta(seconds=1)),
        )
        self.assertEqual(self.kept(), {"edge"})

    def test_on_duty_the_answer_is_what_it_always_was(self):
        self.duty(500)
        self.assertEqual(
            self.batch(self.fix("working", self.ago(1))),
            {"stored": 1, "duplicates": 0, "rejected": []},
        )
        self.assertEqual(self.single("working-too", self.now).status_code, 201)

    def test_yesterdays_logout_says_nothing_about_today(self):
        """Not even to a phone whose clock is twenty minutes slow and stamps its
        first fixes before the Login."""
        self.duty(1500, 1000)
        self.duty(2)
        self.batch(self.fix("slow-clock", self.ago(20)), self.fix("now", self.now))
        self.assertEqual(self.kept(), {"slow-clock", "now"})

    def test_an_evening_delivered_after_the_next_login_is_still_that_evening(self):
        """Logout in a browser with the phone out of signal: it records on, and
        everything it held arrives when the next morning's Login starts it."""
        self.duty(24 * 60 + 540, 24 * 60)
        self.duty(120)
        answer = self.batch(
            self.fix("yesterday-at-work", self.ago(24 * 60 + 60)),
            self.fix("yesterdays-logout", self.ago(24 * 60)),
            self.fix("way-home", self.ago(24 * 60 - 30)),
            self.fix("home", self.ago(20 * 60)),
            self.fix("today", self.ago(60)),
        )
        self.assertEqual((answer["stored"], answer["after_logout"]), (3, 2))
        self.assertEqual(self.kept(), {"yesterday-at-work", "yesterdays-logout", "today"})
        self.assertEqual(self.single("home-too", self.ago(19 * 60)).status_code, 200)
        self.assertEqual(self.single("today-too", self.ago(59)).status_code, 201)
        self.assertNotIn("home-too", self.kept())

    def test_between_a_logout_and_a_late_call_the_phone_is_their_own(self):
        """Logout at one, called out again at five."""
        self.duty(540, 300)
        self.duty(60)
        self.batch(
            self.fix("morning", self.ago(400)),
            self.fix("afternoon-at-home", self.ago(200)),
            self.fix("late-call", self.ago(30)),
        )
        self.assertEqual(self.kept(), {"morning", "late-call"})

    def test_nobody_without_a_duty_on_record_loses_anything(self):
        self.batch(self.fix("no-duty", self.ago(10)))
        self.assertEqual(self.single("no-duty-too", self.ago(9)).status_code, 201)
        self.assertEqual(self.kept(), {"no-duty", "no-duty-too"})

    def test_a_duty_the_midnight_sweep_ended_is_left_as_it_was(self):
        """Nobody pressed Logout. `ended_at` is only the last fix the server
        had, and the afternoon a phone held arrives after it."""
        self.duty(1500, 1300, auto_closed=True)
        self.batch(self.fix("afternoon", self.ago(1200)), self.fix("late", self.ago(700)))
        self.assertEqual(self.kept(), {"afternoon", "late"})

    def test_an_older_duty_still_open_keeps_everything(self):
        """Two starts that landed together."""
        self.duty(500)
        self.duty(499, 30)
        self.batch(self.fix("still-on", self.ago(10)))
        self.assertEqual(self.kept(), {"still-on"})

    def test_a_logout_the_office_put_right_keeps_everything_again(self):
        """Logout pressed by mistake in a browser; the phone was never told and
        records on. The office clears it, or writes a second record: from then
        on the day is a day's work again, whether or not the app was opened."""
        row = self.login()
        self.duty(500, 60)
        Attendance.objects.filter(pk=row.pk).update(outtime=self.ago(60))
        self.batch(self.fix("while-logged-out", self.ago(40)))
        self.assertEqual(self.kept(), set())

        Attendance.objects.filter(pk=row.pk).update(outtime=None)
        self.batch(self.fix("cleared", self.ago(20)))
        self.assertEqual(self.kept(), {"cleared"})

        Attendance.objects.filter(pk=row.pk).update(outtime=self.ago(60))
        second = self.login()
        self.batch(self.fix("second-record", self.ago(10)))
        self.assertEqual(self.kept(), {"cleared", "second-record"})

        # An Absent or Half Day mark is a date, not a Login: the Logout stands.
        midnight = timezone.localtime(self.now).replace(hour=0, minute=0)
        Attendance.objects.filter(pk=second.pk).update(intime=midnight, status="Half Day")
        self.batch(self.fix("half-day-mark", self.ago(5)))
        self.assertEqual(self.kept(), {"cleared", "second-record"})

    def test_a_logout_the_office_moved_later_is_the_one_that_counts(self):
        """The 11:59 PM rule moves it too: it fills in the Logout the office had
        cleared, and the phone may deliver that evening after midnight."""
        row = self.login()
        self.duty(500, 60)
        Attendance.objects.filter(pk=row.pk).update(outtime=self.ago(20))
        self.batch(self.fix("before-it", self.ago(30)), self.fix("after-it", self.ago(10)))
        self.assertEqual(self.kept(), {"before-it"})

        Attendance.objects.filter(pk=row.pk).update(
            outtime=self.now + minutes(359), auto_closed_out=True
        )
        self.now += minutes(420)  # 1:00 AM
        self.batch(
            self.fix("evening", self.ago(200)),
            self.fix("past-midnight", self.ago(20)),
        )
        self.assertEqual(self.kept(), {"before-it", "evening"})

    def test_a_logout_moved_earlier_takes_nothing_back(self):
        """On duty until half past five by the phone, whatever the register
        says afterwards."""
        row = self.login()
        self.duty(500, 30)
        Attendance.objects.filter(pk=row.pk).update(outtime=self.ago(300))
        self.batch(self.fix("on-duty", self.ago(120)))
        self.assertEqual(self.kept(), {"on-duty"})

    def test_somebody_elses_logout_is_not_theirs(self):
        other = Employee.objects.create(
            employee_name="Somebody Else", email="else@example.com", role="Field Engineer",
            department="Service", branch="Chennai", salary=Decimal("20000"),
        )
        self.duty(500)
        self.duty(500, 30, engineer=other)
        self.batch(self.fix("mine", self.ago(10)))
        self.assertEqual(self.kept(), {"mine"})

    def test_a_fix_sent_again_after_the_logout_answers_as_before(self):
        session = self.duty(500)
        self.batch(self.fix("sent", self.ago(1)))
        self.single("sent-alone", self.ago(1))
        DutySession.objects.filter(pk=session.pk).update(ended_at=self.now)
        self.now += minutes(30)
        self.assertEqual(
            self.batch(self.fix("sent", self.ago(31))),
            {"stored": 0, "duplicates": 1, "rejected": []},
        )
        again = self.single("sent-alone", self.ago(31))
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.data["id"], LocationPing.objects.get(client_key="sent-alone").pk)
        self.assertEqual(LocationPing.objects.count(), 2)

    def test_duties_that_cannot_be_read_cost_nobody_a_fix(self):
        self.duty(500, 30)
        with mock.patch("cases.models.DutySession.objects.filter", side_effect=DatabaseError("down")):
            with self.assertLogs("cases.pings", level="ERROR"):
                self.batch(self.fix("kept", self.ago(10)))
        self.assertEqual(self.kept(), {"kept"})

    def test_what_the_phone_noticed_is_kept_without_the_place(self):
        """A "network back" after the Logout ends an outage that began on duty,
        so the event stays -- but not where the phone was."""
        self.duty(500, 30)
        answer = self.phone.post(
            "/api/tracking/events/",
            {
                "events": [
                    {"kind": "net_off", "at": self.ago(60).isoformat(), "client_key": "off",
                     "latitude": 13.05, "longitude": 80.21},
                    {"kind": "net_on", "at": self.ago(10).isoformat(), "client_key": "on",
                     "latitude": 13.09, "longitude": 80.29},
                ]
            },
            format="json",
        )
        self.assertEqual(answer.status_code, 201, answer.data)
        self.assertEqual(answer.data["stored"], 2)
        places = {
            event.client_key: (event.latitude, event.longitude)
            for event in PhoneEvent.objects.all()
        }
        self.assertEqual(places, {"off": (13.05, 80.21), "on": (None, None)})

    def test_the_board_stays_at_the_logout(self):
        """The row of somebody logged out showed the day's last position, and
        the day's last position was on the way home."""
        office = User.objects.create_user(
            username="office-home-time", password="x", role="superadmin", is_superuser=True
        )
        board = APIClient()
        board.force_authenticate(office)
        self.duty(500, 30)
        self.batch(self.fix("at-work", self.ago(31), latitude=13.05))
        self.batch(self.fix("going-home", self.ago(10), latitude=13.20))
        answer = board.get("/api/tracking/roster/")
        self.assertEqual(answer.status_code, 200, answer.data)
        rows = answer.data["engineers"] if isinstance(answer.data, dict) else answer.data
        row = next(r for r in rows if r["engineer_name"] == "Evening Engineer")
        self.assertAlmostEqual(float(row["latitude"]), 13.05)


class LogoutEndsTheDutyTests(AfterLogoutCase):
    """Logout is one press. The duty used to end only when the app asked for
    that as well, in a second request that could be lost -- and by then the
    Logout button was gone."""

    def test_the_logout_ends_the_duty(self):
        self.login()
        session = self.duty(500)
        self.assertEqual(self.logout().status_code, 200)
        session.refresh_from_db()
        self.assertEqual(session.ended_at, self.now)
        self.assertFalse(session.auto_closed)

        # The app still asks, a moment later. That is a success and moves nothing.
        ended = self.now
        self.now += datetime.timedelta(seconds=3)
        answer = self.phone.post("/api/tracking/end_duty/")
        self.assertEqual((answer.status_code, answer.data["on_duty"]), (200, False))
        session.refresh_from_db()
        self.assertEqual(session.ended_at, ended)

    def test_two_open_duties_both_end(self):
        self.login()
        self.duty(500)
        self.duty(499)
        self.logout()
        self.assertFalse(DutySession.objects.filter(ended_at__isnull=True).exists())

    def test_the_apps_own_request_ends_both_too(self):
        self.duty(500)
        self.duty(499)
        answer = self.phone.post("/api/tracking/end_duty/")
        self.assertEqual((answer.status_code, answer.data["on_duty"]), (200, False))

    def test_a_duty_forgotten_yesterday_is_not_stamped_with_todays_logout(self):
        self.login()
        forgotten = self.duty(24 * 60 + 500)
        last = LocationPing.objects.create(
            engineer=self.engineer, latitude=13.05, longitude=80.21,
            timestamp=self.ago(24 * 60 + 100), received_at=self.ago(24 * 60 + 100),
        )
        today = self.duty(500)
        self.logout()
        forgotten.refresh_from_db()
        today.refresh_from_db()
        self.assertEqual((forgotten.ended_at, forgotten.auto_closed), (last.timestamp, True))
        self.assertEqual((today.ended_at, today.auto_closed), (self.now, False))

    def test_a_logout_that_is_refused_ends_nothing(self):
        """Too far from the place of work: the day goes on, and the way back is
        what the recording is for."""
        self.login()
        session = self.duty(500)
        Employee.objects.filter(pk=self.engineer.pk).update(
            flexible_location=False, work_lat=11.0, work_lon=77.0
        )
        self.phone.force_authenticate(User.objects.get(pk=self.user.pk))
        self.assertEqual(self.logout().status_code, 403)
        session.refresh_from_db()
        self.assertIsNone(session.ended_at)

    def test_the_logout_is_saved_even_when_the_duty_cannot_be_ended(self):
        row = self.login()
        with mock.patch(
            "cases.views.TrackingViewSet.end_open_duty", side_effect=DatabaseError("down")
        ):
            with self.assertLogs("attendance.views", level="ERROR"):
                answer = self.logout()
        self.assertEqual(answer.status_code, 200, answer.data)
        row.refresh_from_db()
        self.assertEqual(row.outtime, self.now)

    def test_somebody_with_no_duty_logs_out_as_ever(self):
        row = self.login()
        self.assertEqual(self.logout().status_code, 200)
        row.refresh_from_db()
        self.assertEqual(row.outtime, self.now)
        self.assertFalse(DutySession.objects.exists())

    def test_nobody_elses_duty_is_touched(self):
        other = Employee.objects.create(
            employee_name="Somebody Else", email="else@example.com", role="Field Engineer",
            department="Service", branch="Chennai", salary=Decimal("20000"),
        )
        theirs = self.duty(500, engineer=other)
        self.login()
        self.duty(500)
        self.logout()
        theirs.refresh_from_db()
        self.assertIsNone(theirs.ended_at)


class WhetherAPhoneRecordsItTests(AfterLogoutCase):
    """An app that did not start the duty itself records it only while no phone
    has. One engineer signed in on two phones is two routes in one day."""

    def recorded(self):
        answer = self.phone.get("/api/tracking/duty/")
        self.assertEqual(answer.status_code, 200)
        return answer.data["on_duty"], answer.data["recorded"]

    def test_not_before_the_first_position(self):
        self.assertEqual(self.recorded(), (False, False))
        self.login(began=10)
        self.duty(600, ended=300)
        self.batch(self.fix("this-morning", self.ago(400)))
        self.duty(10)
        self.assertEqual(self.recorded(), (True, False))
        self.batch(self.fix("first", self.ago(9)))
        self.assertEqual(self.recorded(), (True, True))

    def test_a_first_position_from_just_before_the_duty_counts(self):
        """The phone's own clock, and the fix it had at the tap."""
        self.login(began=10)
        self.duty(10)
        self.batch(self.fix("at-the-tap", self.ago(11)))
        self.assertEqual(self.recorded(), (True, True))

    def test_somebody_elses_positions_do_not(self):
        other = Employee.objects.create(
            employee_name="Another Engineer", email="another@example.com",
            role="Field Engineer", department="Service", branch="Chennai", salary=Decimal("20000"),
        )
        LocationPing.objects.create(
            engineer=other, latitude=13.05, longitude=80.21, timestamp=self.ago(5)
        )
        self.login(began=10)
        self.duty(10)
        self.assertEqual(self.recorded(), (True, False))


class NoDutyByItselfAfterTheLogoutTests(AfterLogoutCase):
    """The app puts a missing duty right by itself when it opens. It reads the
    day off a list that can be older than the Logout, and the duty it opened
    then recorded the way home until 12:00 AM."""

    def start(self, **body):
        answer = self.phone.post("/api/tracking/start_duty/", body, format="json")
        return answer.status_code, answer.data["on_duty"]

    def test_the_app_by_itself_opens_none(self):
        self.login()
        self.duty(500)
        self.logout()
        self.now += minutes(1)
        self.assertEqual(self.start(**{"from": "repair"}), (200, False))
        self.assertEqual(DutySession.objects.count(), 1)

    def test_with_no_logout_it_still_puts_the_duty_right(self):
        self.login()
        self.assertEqual(self.start(**{"from": "repair"}), (201, True))
        self.assertEqual(DutySession.objects.count(), 1)

    def test_a_logout_tapped_by_mistake_and_put_right_does_not_block_it(self):
        """The office clears the Logout, or writes a second record for the day.
        Either way the day goes on, and so must its duty."""
        row = self.login()
        self.duty(500)
        self.logout()
        self.now += minutes(20)
        Attendance.objects.filter(pk=row.pk).update(outtime=None)
        self.assertEqual(self.start(**{"from": "repair"}), (201, True))

        self.phone.post("/api/tracking/end_duty/")
        Attendance.objects.filter(pk=row.pk).update(outtime=self.now)
        self.assertEqual(self.start(**{"from": "repair"}), (200, False))
        self.login()  # The second record: logged in, not logged out.
        self.assertEqual(self.start(**{"from": "repair"}), (201, True))

    def test_a_check_in_after_the_logout_still_opens_one(self):
        """A late call. Somebody pressed a button for it."""
        self.login()
        self.duty(500)
        self.logout()
        self.assertEqual(self.start(**{"from": "check_in"}), (201, True))
        # And the app, opened again on that call, carries on with it.
        self.assertEqual(self.start(**{"from": "repair"}), (201, True))
        self.assertEqual(DutySession.objects.count(), 2)
        self.batch(self.fix("late-call", self.now))
        self.assertEqual(self.kept(), {"late-call"})

    def test_a_page_that_does_not_say_is_refused(self):
        """Opened before this was released, and still open. It records after
        any success, whatever the answer says, so it is told no."""
        self.login()
        self.assertEqual(self.start(), (201, True))  # Its Login.
        self.logout()
        answer = self.phone.post("/api/tracking/start_duty/")
        self.assertEqual(answer.status_code, 409)
        self.assertIn("logged out", answer.data["detail"])
        self.assertEqual(DutySession.objects.count(), 1)

        # On a late call it carries on with the duty the Check In opened.
        self.start(**{"from": "check_in"})
        self.assertEqual(self.start(), (201, True))
        self.assertEqual(DutySession.objects.count(), 2)

    def test_a_login_on_a_day_the_office_had_marked_starts_its_duty(self):
        """Marked Half Day with its times, and then they come in after all. The
        Login goes on that row, over a Logout older than itself."""
        midnight = self.now.replace(hour=0)
        marked = Attendance.objects.create(
            employee=self.engineer, employee_name="Evening Engineer", role="Field Engineer",
            department="Service", salary=Decimal("20000"), intime=midnight,
            outtime=self.ago(240), status="Half Day",
        )
        answer = self.phone.post(
            "/api/attendance/check_in/", {"latitude": 13.05, "longitude": 80.21}, format="json"
        )
        self.assertEqual(answer.status_code, 200, answer.data)
        marked.refresh_from_db()
        self.assertEqual((marked.intime, marked.outtime), (self.now, self.ago(240)))
        self.now += minutes(1)
        self.assertEqual(self.start(), (201, True))

    def test_a_logout_typed_in_for_later_on_blocks_nobody(self):
        """The office fills in the whole day in the morning."""
        row = self.login()
        Attendance.objects.filter(pk=row.pk).update(outtime=self.now + minutes(30))
        self.assertEqual(self.start(), (201, True))
