# --------------------------------------------------------------------------------
#       Attendance Services
# --------------------------------------------------------------------------------

# STANDARD LIBRARY
from datetime import date as datetime_date

# DJANGO
from django.utils import timezone

# THIRD PARTY

# APPLICATION SPECIFIC
from core.models import AuditLog
from attendance.models import AttendanceLog
from attendance.services import (
    get_attendance_policy, save_attendance_policy,
    get_daily_attendance_summary, get_monthly_attendance_summary,
    is_holiday_or_weekly_off
)

class AttendanceService:
    @staticmethod
    def clock_in(employee, verification_data=None, organization=None):
        today = timezone.localdate()
        active_log = AttendanceLog.objects.filter(
            employee=employee,
            date=today,
            clockOut__isnull=True,
            is_deleted=False
        ).first()
        if active_log:
            raise ValueError('Already clocked in today')

        sanitized_coords = {}
        photo = None
        if isinstance(verification_data, dict):
            raw_coords = verification_data.get('coords', {})
            if isinstance(raw_coords, dict):
                lat = raw_coords.get('lat')
                lon = raw_coords.get('lon')
                if lat is not None and lon is not None:
                    try:
                        sanitized_coords['lat'] = float(lat)
                        sanitized_coords['lon'] = float(lon)
                    except (ValueError, TypeError):
                        pass
            photo = verification_data.get('photo')

        org = organization or employee.organization
        policy = get_attendance_policy(org, today) if org else None
        auto_approve = policy.auto_approve_attendance if policy else False
        initial_status = 'Approved' if auto_approve else 'Pending Approval'

        now = timezone.now()
        log = AttendanceLog.objects.create(
            employee=employee,
            employeeName=f"{employee.first_name} {employee.last_name}".strip() or employee.email,
            date=today,
            clockIn=now,
            clockOut=None,
            totalDuration="0",
            verificationPhoto=photo,
            verificationLocation=sanitized_coords,
            status=initial_status
        )

        AuditLog.objects.create(
            organization=org,
            employee=employee,
            employeeName=f"{employee.first_name} {employee.last_name}".strip() or employee.email,
            action="Clocked In",
            details=f"Employee clocked in at {timezone.localtime(now).strftime('%H:%M:%S')}."
        )
        return log

    @staticmethod
    def clock_out(employee, organization=None):
        log = AttendanceLog.objects.filter(
            employee=employee,
            clockOut__isnull=True,
            is_deleted=False
        ).order_by('-date', '-id').first()
        if not log:
            raise ValueError('No active clock-in session found')

        now = timezone.now()
        log.clockOut = now
        duration_seconds = max(0, int((now - log.clockIn).total_seconds()))
        log.totalDuration = str(duration_seconds)
        log.save()

        hours = duration_seconds // 3600
        minutes = (duration_seconds % 3600) // 60
        seconds = duration_seconds % 60
        duration_str = f"{hours:02d}:{minutes:02d}:{seconds:02d}"

        AuditLog.objects.create(
            organization=organization or employee.organization,
            employee=employee,
            employeeName=f"{employee.first_name} {employee.last_name}".strip() or employee.email,
            action="Clocked Out",
            details=f"Employee clocked out at {timezone.localtime(now).strftime('%H:%M:%S')}. Duration: {duration_str}."
        )
        return log
