"""The demo's people and records. Every name, number and place is made up."""
import datetime as dt
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils import timezone

FIELD = "playreview"
ADMIN = "playreviewadmin"
# Away from the numbers of real users: a phone keys what it holds by user id.
FIRST_USER_ID = 900001

PEOPLE = [
    # name, branch, role, department, salary
    ("Demo Engineer", "Chennai", "Service Engineer", "Field Service", 24000),
    ("Asha Sample", "Chennai", "HR Executive", "HR", 26000),
    ("Bala Sample", "Vellore", "Service Engineer", "Field Service", 22000),
    ("Chitra Sample", "Salem", "Accountant", "Accounts", 28000),
    ("Deepak Sample", "Hosur", "Service Engineer", "Field Service", 21000),
    ("Esther Sample", "Kanchipuram", "Coordinator", "Operations", 20000),
]
CUSTOMERS = [
    ("Sample Traders", "Printer not working", 13.0827, 80.2707),
    ("Example Stores", "Laptop screen flickers", 13.0604, 80.2496),
    ("Demo School", "Desktop will not start", 13.0358, 80.2444),
]


def _at(day, hour, minute=0):
    return timezone.make_aware(dt.datetime.combine(day, dt.time(hour, minute)))


def _only_demo():
    db = settings.DATABASES["default"]
    if not (db["ENGINE"].endswith("sqlite3") and "play_demo" in str(db["NAME"])):
        raise ImproperlyConfigured("The demo data goes only into the demo database.")


@transaction.atomic
def fill_demo():
    from authentication.models import User
    from employees.models import Asset, Employee, Performance, Task
    from attendance.models import LeaveRequest
    from onboarding.models import Candidate
    from staffrequests.models import EmployeeRequest

    _only_demo()
    if User.objects.exists():
        return
    if len(settings.DEMO_PASSWORD) < 10:
        raise ImproperlyConfigured("Set DEMO_PASSWORD (10 characters or more).")

    field = User(id=FIRST_USER_ID, username=FIELD, first_name="Demo", last_name="Engineer", role="employee")
    field.allowed_sections = {
        s: ["Own"] for s in ("attendance", "payslips", "leaves", "tasks", "performance")
    }
    admin = User(id=FIRST_USER_ID + 1, username=ADMIN, first_name="Demo", last_name="Admin", role="superadmin")
    for user in (field, admin):
        user.set_password(settings.DEMO_PASSWORD)
        user.save()

    today = timezone.localdate()
    staff = []
    for n, (name, branch, role, department, salary) in enumerate(PEOPLE, 1):
        basic = Decimal(salary) / 2
        staff.append(Employee.objects.create(
            user=field if n == 1 else None,
            employee_name=name, branch=branch, emp_code=str(n), role=role, department=department,
            email=f"demo{n}@example.com", phone=f"000000000{n}", salary=salary,
            basic=basic, hra=basic / 2, personal_allowance=basic / 2,
            epf=1800, employer_epf=1800, prof_tax=208,
            work_lat=13.0827, work_lon=80.2707, flexible_location=True,
            date_of_joining=today - dt.timedelta(days=400),
        ))
    me = staff[0]

    Task.objects.create(title="Update the stock list", description="Count the spare parts in the van.",
                        assigned_to=me, assigned_by=admin, due_date=today + dt.timedelta(days=5))
    Task.objects.create(title="Submit travel bills", description="This month's bills.", status="completed",
                        assigned_to=me, assigned_by=admin, due_date=today - dt.timedelta(days=3))
    Performance.objects.create(employee=me, reviewer=admin, review_period="Last quarter", work_quality=8,
                               attendance=9, communication=8, dependability=9, comments="Good work.")
    Asset.objects.create(asset_name="Demo laptop", asset_type="Laptop", serial_number="DEMO-001",
                         status="assigned", assigned_to=me, cost=40000)
    Asset.objects.create(asset_name="Demo printer", asset_type="Printer", serial_number="DEMO-002", cost=9000)
    LeaveRequest.objects.create(employee=me, reason="Family function", status="Approved",
                                start_date=today - dt.timedelta(days=20), end_date=today - dt.timedelta(days=20))
    LeaveRequest.objects.create(employee=staff[2], reason="Personal work",
                                start_date=today + dt.timedelta(days=4), end_date=today + dt.timedelta(days=4))
    EmployeeRequest.objects.create(employee=me, request_type="petrol_advance", amount=500, reason="Site visits")
    EmployeeRequest.objects.create(employee=staff[4], request_type="expense", amount=350, reason="Courier")
    for n, name in enumerate(("Farah Candidate", "Gopal Candidate"), 1):
        Candidate.objects.create(name=name, phone_number=f"000000001{n}", email=f"candidate{n}@example.com",
                                 qualification="Diploma", years_of_experience=2, expecting_salary=20000)

    _bring_up_to(today)


def _bring_up_to(today):
    """Attendance for the past 70 days, and the last two pay cycles' payslips."""
    from rest_framework.test import APIRequestFactory, force_authenticate
    from attendance.models import Attendance
    from authentication.models import User
    from employees.models import Employee
    from payrollpayslip.models import Payslip
    from payrollpayslip.views import PayslipViewSet

    staff = list(Employee.objects.filter(email__startswith="demo", status="active").order_by("id"))
    first = _at(today - dt.timedelta(days=70), 0)
    have = {
        (e, timezone.localdate(t))
        for e, t in Attendance.objects.filter(intime__gte=first).values_list("employee_id", "intime")
    }
    rows = []
    for back in range(70, 0, -1):
        day = today - dt.timedelta(days=back)
        for n, emp in enumerate(staff):
            if (emp.id, day) in have:
                continue
            row = Attendance(employee=emp, employee_name=emp.employee_name, role=emp.role,
                             department=emp.department, salary=emp.salary)
            if day.weekday() == 6:
                row.status, row.intime = "Leave", _at(day, 0)
            elif (day.toordinal() + 7 * n) % 29 == 0:
                row.status, row.intime = "Absent", _at(day, 0)
            else:
                row.status = "Present"
                row.intime, row.outtime = _at(day, 9, 5 + 3 * n), _at(day, 18, 10 + 2 * n)
            rows.append(row)
    Attendance.objects.bulk_create(rows)

    # A cycle is named for the month it ends in, on the 24th.
    end = today.replace(day=24) if today.day > 24 else (today.replace(day=1) - dt.timedelta(days=1)).replace(day=24)
    admin = User.objects.filter(username=ADMIN).first()
    for month_end in (end, (end.replace(day=1) - dt.timedelta(days=1)).replace(day=24)):
        if admin is None or Payslip.objects.filter(month=month_end.month, year=month_end.year).exists():
            continue
        request = APIRequestFactory().post("/", {"month": month_end.month, "year": month_end.year}, format="json")
        force_authenticate(request, admin)
        PayslipViewSet.as_view({"post": "generate_all"})(request)
        # An employee sees a payslip once the office has sent it.
        Payslip.objects.filter(month=month_end.month, year=month_end.year).update(sent_at=timezone.now())


@transaction.atomic
def start_fresh_day(username):
    from attendance.models import Attendance
    from authentication.models import User
    from cases.models import Case, DutySession, LocationPing, PhoneEvent
    from employees.models import Employee

    _only_demo()
    if username.strip().lower() not in (FIELD, ADMIN):
        return
    today = timezone.localdate()
    _bring_up_to(today)
    me = Employee.objects.filter(user__username=FIELD).first()
    if me is None or username.strip().lower() != FIELD:
        return

    Attendance.objects.filter(employee=me, intime__gte=_at(today, 0)).delete()
    DutySession.objects.filter(engineer=me).delete()
    LocationPing.objects.filter(engineer=me).delete()
    PhoneEvent.objects.filter(engineer=me).delete()
    Case.objects.filter(assigned_to=me).delete()
    admin = User.objects.filter(username=ADMIN).first()
    for name, title, lat, lon in CUSTOMERS:
        Case.objects.create(customer_name=name, title=title, address="Sample Street, Chennai",
                            customer_phone="0000000000", latitude=lat, longitude=lon, status="assigned",
                            assigned_to=me, assigned_by=admin, assigned_at=timezone.now(), plan_date=today)
