"""Fill an EMPTY database with made-up people for the Teqtus client demo.

Every name, phone number, email and amount here is invented. It refuses to run
against a database that already has employees, so it can never be pointed at
real data by mistake.

    python manage.py seed_demo --password Demo@123
"""
import datetime
import random
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from rest_framework.test import APIClient

from attendance.absence import DAY_MARK
from attendance.models import Attendance, LeaveRequest
from authentication.models import User
from employees.models import Asset, Employee, Performance, Task
from onboarding.models import Candidate, OfferLetter
from payrollpayslip.models import BranchFinancial, Payslip

FIRST = ["Arun", "Karthik", "Priya", "Divya", "Suresh", "Ramesh", "Lakshmi", "Vignesh", "Meena", "Prakash",
         "Anitha", "Senthil", "Gokul", "Kavya", "Naveen", "Deepa", "Harish", "Sathya", "Bala", "Revathi",
         "Manoj", "Keerthana", "Dinesh", "Swetha", "Ajith"]
LAST = ["Kumar", "R", "S", "M", "Raj", "Babu", "N", "Krishnan", "Selvam", "V"]
BRANCHES = ["Chennai", "Chennai", "Vellore", "Salem", "Kanchipuram", "Hosur"]
ROLES = [("Service Engineer", "Service"), ("Service Engineer", "Service"), ("Service Engineer", "Service"),
         ("Senior Engineer", "Service"), ("Call Coordinator", "Operations"), ("Accounts Executive", "Accounts"),
         ("Store Keeper", "Stores"), ("HR Executive", "HR")]
CITY_POS = {"Chennai": (13.0827, 80.2707), "Vellore": (12.9165, 79.1325), "Salem": (11.6643, 78.1460),
            "Kanchipuram": (12.8342, 79.7036), "Hosur": (12.7409, 77.8253)}


def structure(gross):
    basic = round(gross * 0.5)
    hra = round(basic * 0.5)
    conveyance, child_edu = 1600, 200
    personal = gross - basic - hra - conveyance - child_edu
    epf = min(1800, round(basic * 0.12))
    return dict(salary=gross, basic=basic, hra=hra, conveyance=conveyance, child_edu=child_edu,
                personal_allowance=personal, incentive=0, other_earnings=0, epf=epf,
                esi=round(gross * 0.0075) if gross <= 21000 else 0, prof_tax=Decimal("208.30"),
                employer_epf=epf, employer_esi=round(gross * 0.0325) if gross <= 21000 else 0,
                petrol_allowance=3000 if gross < 30000 else 0)


class Command(BaseCommand):
    help = "Fill an empty Payroll database with invented demo data."

    def add_arguments(self, parser):
        parser.add_argument("--password", default="Demo@123")
        parser.add_argument("--seed", type=int, default=7)

    def handle(self, *args, password, seed, **options):
        if Employee.objects.exists():
            raise CommandError("This database already has employees: seed_demo only fills an empty one.")
        rng = random.Random(seed)
        today = timezone.localdate()

        def user(username, role, first, last, **extra):
            u = User.objects.create_user(username=username, password=password, role=role,
                                         first_name=first, last_name=last, plain_password=password, **extra)
            return u

        admin = user("admin", "superadmin", "Demo", "Admin", is_staff=True, is_superuser=True)
        hr = user("hr", "hr", "Hema", "Rani")

        employees = []
        used = set()
        for i in range(25):
            first = FIRST[i]
            last = rng.choice(LAST)
            name = f"{first} {last}"
            branch = BRANCHES[i % len(BRANCHES)]
            role, dept = ROLES[i % len(ROLES)] if i else ("Service Engineer", "Service")
            gross = rng.choice([18000, 21000, 24000, 26000, 28000, 32000, 36000])
            phone = f"90000{10000 + i * 37:05d}"
            uname = "employee" if i == 0 else f"{first.lower()}.{last.lower()}"
            while uname in used:
                uname += "1"
            used.add(uname)
            u = user(uname, "employee", first, last, phone_number=phone, assigned_branch=branch,
                     allowed_sections={"attendance": ["All"], "payslips": ["All"], "leaves": ["All"]})
            lat, lon = CITY_POS[branch]
            joined = today - datetime.timedelta(days=rng.randint(200, 1400))
            emp = Employee.objects.create(
                user=u, employee_name=name, branch=branch, emp_code=str(i + 1),
                email=f"{uname}@demo.teqtus.in", phone=phone, role=role, department=dept,
                work_lat=lat, work_lon=lon, flexible_location=(dept == "Service"),
                status="active", date_of_joining=joined, **structure(gross),
            )
            employees.append(emp)

        # Attendance: the last 100 days, Mondays to Saturdays.
        tz = timezone.get_current_timezone()
        rows = []
        for back in range(100, 0, -1):
            day = today - datetime.timedelta(days=back)
            if day.weekday() == 6:
                continue
            for emp in employees:
                r = rng.random()
                status = ("Present" if r < 0.82 else "Late" if r < 0.89 else "Half Day" if r < 0.92
                          else "Leave" if r < 0.97 else "Absent")
                # Absent and Leave days carry the day at the office's mark
                # time, as attendance/absence.py writes them.
                intime = timezone.make_aware(datetime.datetime.combine(day, DAY_MARK), tz)
                outtime = None
                if status in ("Present", "Late", "Half Day"):
                    start = datetime.time(9, rng.randint(0, 14)) if status != "Late" else datetime.time(9, rng.randint(31, 59))
                    intime = timezone.make_aware(datetime.datetime.combine(day, start), tz)
                    hours = 4.5 if status == "Half Day" else rng.uniform(8.5, 10)
                    outtime = intime + datetime.timedelta(hours=hours)
                rows.append(Attendance(employee=emp, employee_name=emp.employee_name, role=emp.role,
                                       department=emp.department, salary=emp.salary, intime=intime,
                                       outtime=outtime, status=status))
        Attendance.objects.bulk_create(rows, batch_size=1000)

        reasons = ["Family function", "Medical appointment", "Personal work", "Fever", "Travel to native"]
        for emp in rng.sample(employees, 10):
            start = today + datetime.timedelta(days=rng.randint(-40, 20))
            LeaveRequest.objects.create(employee=emp, leave_type=rng.choice(["Leave", "Leave", "Permission"]),
                                        reason=rng.choice(reasons), start_date=start,
                                        end_date=start + datetime.timedelta(days=rng.randint(0, 2)),
                                        status=rng.choice(["Pending", "Approved", "Approved", "Rejected"]))

        # Payslips through the app's own generator, for the last three cycles
        # that have closed (a cycle runs 25th to 24th).
        api = APIClient()
        api.force_authenticate(hr)
        cycle_end = today.replace(day=24) if today.day > 24 else (today.replace(day=1) - datetime.timedelta(days=1)).replace(day=24)
        months = []
        d = cycle_end
        for _ in range(3):
            months.append((d.month, d.year))
            d = (d.replace(day=1) - datetime.timedelta(days=1))
        for month, year in reversed(months):
            response = api.post("/api/payslips/generate_all/", {"month": month, "year": year}, format="json",
                                HTTP_HOST="localhost")
            if response.status_code != 200:
                raise CommandError(f"Payslip generation for {month}/{year} failed: {response.status_code} {response.data}")
        older = months[1:]
        for month, year in older:
            Payslip.objects.filter(month=month, year=year).update(sent_at=timezone.now(), status="Paid")
        Payslip.objects.filter(month=months[0][0], year=months[0][1]).update(sent_at=timezone.now())

        for branch in ["Chennai", "Vellore", "Salem", "Kanchipuram", "Hosur"]:
            for month, year in months:
                BranchFinancial.objects.create(branch=branch, month=month, year=year,
                                               revenue=rng.randint(4, 12) * 100000,
                                               other_expenses=rng.randint(5, 25) * 10000)

        tasks = ["Visit customer for printer jam", "Collect faulty part from site", "Update stock register",
                 "Install laptop at client office", "Submit expense bills", "Follow up pending quotation"]
        for emp in rng.sample(employees, 12):
            Task.objects.create(title=rng.choice(tasks), description="Demo task", assigned_to=emp, assigned_by=hr,
                                status=rng.choice(["pending", "in_progress", "completed"]),
                                priority=rng.choice(["low", "medium", "high"]),
                                due_date=today + datetime.timedelta(days=rng.randint(-5, 10)))
        for emp in rng.sample(employees, 8):
            Performance.objects.create(employee=emp, reviewer=hr, review_period="Q3 2026",
                                       work_quality=rng.randint(6, 10), attendance=rng.randint(6, 10),
                                       communication=rng.randint(5, 10), dependability=rng.randint(6, 10),
                                       comments="Demo review")
        for n, emp in enumerate(rng.sample(employees, 10)):
            Asset.objects.create(asset_name=rng.choice(["Dell Latitude 3440", "HP ProBook 440", "Samsung A15 phone"]),
                                 asset_type=rng.choice(["Laptop", "Phone"]), serial_number=f"DEMO-{1000 + n}",
                                 status="assigned", assigned_to=emp, purchase_date=today - datetime.timedelta(days=300),
                                 cost=rng.choice([45000, 52000, 14000]))

        cand_names = ["Vinoth Kumar", "Sangeetha P", "Rahul M", "Nithya S", "Ashok R", "Pavithra K", "Saran B", "Janani V"]
        actions = ["In Progress", "Interview Scheduled", "Offer Shared", "Waiting For Joining Date", "Salary Discussion",
                   "RNR", "Rejected", "Waiting For Acceptance"]
        for n, name in enumerate(cand_names):
            Candidate.objects.create(name=name, phone_number=f"91000{20000 + n * 53:05d}",
                                     email=f"{name.split()[0].lower()}@example.com", source="Naukri",
                                     qualification=rng.choice(["B.E. ECE", "Diploma EEE", "B.Sc Computer Science"]),
                                     years_of_experience=Decimal(rng.randint(0, 6)), segment=rng.choice(["PC", "Print", "Combo"]),
                                     previous_company=rng.choice(["", "Acme Services", "Bright IT"]),
                                     last_salary=rng.choice([0, 15000, 18000]), expecting_salary=rng.choice([20000, 22000, 25000]),
                                     action=actions[n])
        for n, name in enumerate(cand_names[2:5]):
            OfferLetter.objects.create(ref_no=f"TQ/HR/{today.year}/{101 + n}", name=name, designation="Service engineer",
                                       joining_date=today + datetime.timedelta(days=10 + n * 5),
                                       basic=11000, hra=5500, personal_allowance=2500, created_by=hr)

        self.stdout.write(self.style.SUCCESS(
            f"Demo data: {len(employees)} employees, {Attendance.objects.count()} attendance rows, "
            f"{Payslip.objects.count()} payslips. Logins (password {password}): admin, hr, employee."
        ))
