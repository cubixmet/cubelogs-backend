# --------------------------------------------------------------------------------
#       Attendance Views
# --------------------------------------------------------------------------------

"""
api/views/attendance.py — Attendance management views
"""
import os
import json
from decimal import Decimal

from datetime import datetime, timedelta
from datetime import date as datetime_date

from django.utils import timezone
from django.http import HttpResponse, HttpResponseRedirect
from django.shortcuts import render, redirect
from django.contrib.auth import authenticate, login, logout
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.urls import reverse

from rest_framework import viewsets, status, permissions
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView
from django_filters.rest_framework import DjangoFilterBackend

from django.db.models import Q
from core.mixins import FilterMixinNew, TenantScopedViewSetMixin
from core.tenant import TenantContext
from core.permissions import HasRequiredPermission, ActionPermissionMixin, DRFCheckModePermission, DRFPlanPermissionRequired
from attendance.permissions import IsLeaveOwnerOrManager
from core.decorators import permission_required
from core.module_registry.loader import load_modules
from core.models import AuditLog, OrgSettings, Organization
from users.models import Employee, PERMISSION_FLAGS, Template, OrganizationMembership
from attendance.models import AttendanceLog, Leave, Schedule, OfficeLocation, Holiday, LeaveType, AttendancePolicy, AttendancePeriod, AttendancePeriodEmployeeSnapshot
from subscribers.models import SubscriptionPackage, SubscriberAccount
from attendance.services import (
    calculate_haversine_distance,
    get_attendance_policy, save_attendance_policy,
    get_daily_attendance_summary, get_monthly_attendance_summary,
    is_date_locked, is_date_range_locked,
    validate_attendance_period, finalize_attendance_period, reopen_attendance_period
)

from attendance.api.v1.serializers import (
    AttendanceLogSerializer, TemplateSerializer, OfficeLocationSerializer, ScheduleSerializer,
    OrgSettingsSerializer, AuditLogSerializer, HolidaySerializer, LeaveTypeSerializer, LeaveSerializer,
    AttendancePolicySerializer, AttendancePeriodSerializer, AttendancePeriodEmployeeSnapshotSerializer,
    FinalizePeriodSerializer, ReopenPeriodSerializer
)
from users.filters import TemplateFilter
from attendance.filters import (
    AttendanceLogFilter, ScheduleFilter, LeaveTypeFilter, LeaveFilter, HolidayFilter, OfficeLocationFilter
)




# --------------------------------------------------------------------------------
# AttendanceLogViewSet: ViewSet managing daily employee clock-in and clock-out logs.
# --------------------------------------------------------------------------------
class AttendanceLogViewSet(ActionPermissionMixin, FilterMixinNew, TenantScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = AttendanceLog.objects.all().order_by('-date', '-id')
    serializer_class = AttendanceLogSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_class = AttendanceLogFilter

    required_plan_feature = 'is_attendance_enabled'
    permission_classes_by_action = {
        'list': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired],
        'retrieve': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired],
        'create': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'update': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'partial_update': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'destroy': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'clock_in': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired],
        'clock_out': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired],
    }

    def get_queryset(self):
        qs = super().get_queryset().filter(is_deleted=False)
        user = self.request.user
        if user.is_authenticated:
            active_org = self.get_active_organization()
            if active_org:
                qs = qs.filter(employee__organization=active_org)
            from core.decorators import has_fine_grained_permission
            if not has_fine_grained_permission(user, ['attendance:admin', 'attendance:management_portal']):
                qs = qs.filter(employee=user)
        return qs

    def get_permissions(self):
        if self.action in ['clock_in', 'clock_out', 'list', 'retrieve']:
            self.required_permission = None
        else:
            self.required_permission = ['attendance:admin', 'attendance:management_portal']
        return super().get_permissions()

    @action(detail=False, methods=['post'], url_path='clock-in')
    def clock_in(self, request):
        active_org = self.get_active_organization()
        if not active_org:
            return Response({'error': 'User does not belong to an active organization.'}, status=status.HTTP_403_FORBIDDEN)

        raw_emp_id = request.data.get('employeeId') or request.user.id
        try:
            employee_id = int(raw_emp_id)
        except (ValueError, TypeError):
            return Response({'error': 'Invalid employee ID.'}, status=status.HTTP_400_BAD_REQUEST)

        # Prevent IDOR
        if employee_id != request.user.id:
            from core.decorators import has_fine_grained_permission
            is_admin = has_fine_grained_permission(request.user, ['attendance:admin', 'attendance:management_portal'])
            if not is_admin:
                return Response({'error': 'You do not have permission to clock in on behalf of other employees'}, status=status.HTTP_403_FORBIDDEN)

        employee = Employee.objects.filter(id=employee_id).first()
        if not employee:
            return Response({'error': 'Employee not found'}, status=status.HTTP_404_NOT_FOUND)

        # Verify active organization membership/isolation
        in_active_org = (
            employee.organization_id == active_org.id
            or OrganizationMembership.objects.filter(
                user=employee,
                organization=active_org,
                is_active_in_org=True,
                is_deleted=False
            ).exists()
        )
        if not in_active_org:
            return Response({'error': 'Employee not found in your organization'}, status=status.HTTP_403_FORBIDDEN)

        # Always use authoritative server time & local date (never trust client date)
        now = timezone.now()
        today = timezone.localdate()

        # Employment Eligibility Validation
        if not employee.is_active or getattr(employee, 'employment_status', 'Active') == 'Deactivated':
            return Response({'error': 'Clock In is not available because your employee account is inactive.'}, status=status.HTTP_400_BAD_REQUEST)

        if employee.joining_date and today < employee.joining_date:
            return Response({'error': 'Clock In is not available before your joining date.'}, status=status.HTTP_400_BAD_REQUEST)

        if employee.last_working_date and today > employee.last_working_date:
            return Response({'error': 'Clock In is not available after your last working date.'}, status=status.HTTP_400_BAD_REQUEST)

        org = active_org
        if is_date_locked(org, today):
            return Response(
                {'error': f'Attendance for {today.strftime("%B %Y")} is finalized and locked. Reopen the period to make changes.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        verification_data = request.data.get('verificationData') or {}
        coords = verification_data.get('coords', {}) if isinstance(verification_data, dict) else {}
        photo = verification_data.get('photo') if isinstance(verification_data, dict) else None

        has_valid_photo = (
            isinstance(photo, str) and
            bool(photo.strip()) and
            photo.startswith('data:image/') and
            len(photo) >= 50
        )

        # Exclude soft-deleted office locations
        locations = list(OfficeLocation.objects.filter(organization=org, is_deleted=False))

        lat_val = None
        lon_val = None
        has_valid_coords = False
        raw_lat = coords.get('lat') if isinstance(coords, dict) else None
        raw_lon = coords.get('lon') if isinstance(coords, dict) else None
        if raw_lat is not None and raw_lon is not None:
            try:
                parsed_lat = float(raw_lat)
                parsed_lon = float(raw_lon)
                if (
                    not (parsed_lat == 0.0 and parsed_lon == 0.0)
                    and -90.0 <= parsed_lat <= 90.0
                    and -180.0 <= parsed_lon <= 180.0
                ):
                    lat_val = parsed_lat
                    lon_val = parsed_lon
                    has_valid_coords = True
            except (ValueError, TypeError):
                has_valid_coords = False

        verification_method = None
        is_geofence_verified = False
        min_dist = float('inf')
        nearest_loc = None

        if locations:
            # Validate office locations configuration
            for loc in locations:
                if (
                    loc.lat is None or not (-90.0 <= float(loc.lat) <= 90.0) or
                    loc.lon is None or not (-180.0 <= float(loc.lon) <= 180.0) or
                    loc.radius is None or float(loc.radius) <= 0
                ):
                    return Response(
                        {'error': f"Office location '{loc.name}' configuration needs attention: invalid coordinates ({loc.lat}, {loc.lon}) or radius ({loc.radius})."},
                        status=status.HTTP_400_BAD_REQUEST
                    )

            if has_valid_coords:
                for loc in locations:
                    dist = calculate_haversine_distance(lat_val, lon_val, loc.lat, loc.lon)
                    if dist < min_dist:
                        min_dist = dist
                        nearest_loc = loc
                    if dist <= loc.radius:
                        is_geofence_verified = True

                if not is_geofence_verified and nearest_loc is not None and not has_valid_photo:
                    if min_dist >= 1000.0:
                        dist_display = f"{min_dist / 1000.0:.1f} km from the office"
                    else:
                        dist_display = f"{round(min_dist)} m from the office"
                    return Response(
                        {'error': f"Outside office geofence. You are outside the allowed Clock In area for {nearest_loc.name} ({dist_display}). Verification photo is required."},
                        status=status.HTTP_400_BAD_REQUEST
                    )
        else:
            # Organization has no active OfficeLocation configured -> valid GPS coordinates verify as Remote/Direct
            if has_valid_coords:
                is_geofence_verified = True

        # VERIFICATION SECURITY RULE: VALID LOCATION OR VALID CAMERA FALLBACK PHOTO
        if is_geofence_verified:
            verification_method = 'Location'
        elif has_valid_photo:
            verification_method = 'Camera Fallback'
        else:
            return Response(
                {'error': 'Clock in failed: Verification photo is required when outside office geofence or location is unavailable.'},
                status=status.HTTP_400_BAD_REQUEST
            )

        from django.db import transaction
        with transaction.atomic():
            # Check if already clocked in today (and not clocked out, excluding soft-deleted logs)
            active_log = AttendanceLog.objects.select_for_update().filter(
                employee=employee,
                date=today,
                clockOut__isnull=True,
                is_deleted=False
            ).first()
            if active_log:
                return Response({'error': 'Already clocked in today'}, status=status.HTTP_400_BAD_REQUEST)

            policy = get_attendance_policy(org, today) if org else None
            auto_approve = policy.auto_approve_attendance if policy else False
            initial_status = 'Approved' if auto_approve else 'Pending Approval'

            # Never trust client distance or locationName: construct verificationLocation server-side only
            log_coords = {
                'verification_method': verification_method,
            }
            if has_valid_coords:
                log_coords['lat'] = lat_val
                log_coords['lon'] = lon_val
            if locations:
                if nearest_loc is not None and min_dist < float('inf'):
                    log_coords['distance'] = round(min_dist, 1)
                    log_coords['locationName'] = nearest_loc.name
                else:
                    log_coords['distance'] = 9999
                    log_coords['locationName'] = 'Camera Fallback'
            else:
                if has_valid_coords and is_geofence_verified:
                    log_coords['distance'] = 0
                    log_coords['locationName'] = 'Remote/Direct'
                else:
                    log_coords['distance'] = 9999
                    log_coords['locationName'] = 'Camera Fallback'

            log = AttendanceLog.objects.create(
                employee=employee,
                employeeName=f"{employee.first_name} {employee.last_name}".strip() or employee.email,
                date=today,
                clockIn=now,
                clockOut=None,
                totalDuration="0",
                verificationPhoto=photo if has_valid_photo else None,
                verificationLocation=log_coords,
                status=initial_status
            )

            # Log clock-in event
            AuditLog.objects.create(
                organization=org,
                employee=employee,
                employeeName=f"{employee.first_name} {employee.last_name}".strip() or employee.email,
                action="Clocked In",
                details=f"Employee clocked in at {timezone.localtime(now).strftime('%H:%M:%S')}."
            )

        serializer = self.get_serializer(log)
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['post'], url_path='clock-out')
    def clock_out(self, request):
        active_org = self.get_active_organization()
        if not active_org:
            return Response({'error': 'User does not belong to an active organization.'}, status=status.HTTP_403_FORBIDDEN)

        raw_emp_id = request.data.get('employeeId') or request.user.id
        try:
            employee_id = int(raw_emp_id)
        except (ValueError, TypeError):
            return Response({'error': 'Invalid employee ID.'}, status=status.HTTP_400_BAD_REQUEST)

        # Prevent IDOR
        if employee_id != request.user.id:
            from core.decorators import has_fine_grained_permission
            is_admin = has_fine_grained_permission(request.user, ['attendance:admin', 'attendance:management_portal'])
            if not is_admin:
                return Response({'error': 'You do not have permission to clock out on behalf of other employees'}, status=status.HTTP_403_FORBIDDEN)

        employee = Employee.objects.filter(id=employee_id).first()
        if not employee:
            return Response({'error': 'Employee not found'}, status=status.HTTP_404_NOT_FOUND)

        # Verify active organization matches
        in_active_org = (
            employee.organization_id == active_org.id
            or OrganizationMembership.objects.filter(
                user=employee,
                organization=active_org,
                is_active_in_org=True,
                is_deleted=False
            ).exists()
        )
        if not in_active_org:
            return Response({'error': 'Employee not found in your organization'}, status=status.HTTP_403_FORBIDDEN)

        # Find active clock-in log (where clockOut is null and not soft-deleted)
        log = AttendanceLog.objects.filter(
            employee=employee,
            clockOut__isnull=True,
            is_deleted=False
        ).order_by('-date', '-id').first()
        if not log:
            return Response({'error': 'No active clock-in session found'}, status=status.HTTP_400_BAD_REQUEST)

        now = timezone.now()
        policy = AttendancePolicy.objects.filter(
            organization=active_org,
            is_deleted=False
        ).order_by('-effective_from').first() or get_attendance_policy(active_org, log.date)
        min_session_minutes = policy.minimum_session_minutes if policy else 5

        # Check minimum session duration before clocking out
        if log.clockIn:
            elapsed_seconds = max(0, int((now - log.clockIn).total_seconds()))
            required_seconds = min_session_minutes * 60
            if elapsed_seconds < required_seconds:
                remaining_seconds = required_seconds - elapsed_seconds
                earliest_clock_out = log.clockIn + timedelta(minutes=min_session_minutes)
                clock_in_local = timezone.localtime(log.clockIn)
                earliest_local = timezone.localtime(earliest_clock_out)

                clock_in_time_str = clock_in_local.strftime('%I:%M %p').lstrip('0')
                earliest_time_str = earliest_local.strftime('%I:%M %p').lstrip('0')

                # Log controlled audit event for rejected early attempt
                AuditLog.objects.create(
                    organization=active_org,
                    employee=request.user,
                    employeeName=f"{request.user.first_name} {request.user.last_name}".strip() or request.user.email,
                    action="Clock-Out Attempt Rejected",
                    details=f"Clock-out rejected for {employee.first_name}: Session duration ({elapsed_seconds // 60}m {elapsed_seconds % 60}s) is below minimum required ({min_session_minutes}m)."
                )

                return Response({
                    'error': f"Minimum work session duration is {min_session_minutes} minutes. You clocked in at {clock_in_time_str}. You can clock out after {earliest_time_str}.",
                    'reason': 'minimum_session_not_reached',
                    'minimum_session_minutes': min_session_minutes,
                    'clock_in_time': log.clockIn.isoformat(),
                    'earliest_clock_out_time': earliest_clock_out.isoformat(),
                    'remaining_seconds': remaining_seconds,
                }, status=status.HTTP_400_BAD_REQUEST)

        log.clockOut = now

        # Calculate duration in seconds
        if log.clockIn:
            duration_seconds = max(0, int((now - log.clockIn).total_seconds()))
        else:
            duration_seconds = 0
        log.totalDuration = str(duration_seconds)
        log.save()

        # Log clock-out event
        hours = duration_seconds // 3600
        minutes = (duration_seconds % 3600) // 60
        seconds = duration_seconds % 60
        duration_str = f"{hours:02d}:{minutes:02d}:{seconds:02d}"

        AuditLog.objects.create(
            organization=active_org,
            employee=employee,
            employeeName=f"{employee.first_name} {employee.last_name}".strip() or employee.email,
            action="Clocked Out",
            details=f"Employee clocked out at {timezone.localtime(now).strftime('%H:%M:%S')}. Duration: {duration_str}."
        )

        serializer = self.get_serializer(log)
        return Response(serializer.data, status=status.HTTP_200_OK)

    def perform_create(self, serializer):
        org = self.get_active_organization()
        target_date = serializer.validated_data.get('date')
        if is_date_locked(org, target_date):
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': f'Attendance for {target_date.strftime("%B %Y")} is finalized and locked. Reopen the period to make changes.'})
        super().perform_create(serializer)

    def perform_update(self, serializer):
        user = self.request.user
        org = self.get_active_organization()
        orig_date = serializer.instance.date
        new_date = serializer.validated_data.get('date', orig_date)
        if is_date_locked(org, orig_date) or is_date_locked(org, new_date):
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': 'Attendance for this period is finalized and locked. Reopen the period to make changes.'})
        instance = serializer.save()
        if instance.clockIn and instance.clockOut:
            duration_seconds = max(0, int((instance.clockOut - instance.clockIn).total_seconds()))
            instance.totalDuration = str(duration_seconds)
            instance.save(update_fields=['totalDuration'])
        elif not instance.clockOut:
            instance.totalDuration = None
            instance.save(update_fields=['totalDuration'])

        # Record AuditLog for attendance adjustment/override
        actor_name = f"{user.first_name} {user.last_name}".strip() or user.email if user and user.is_authenticated else "Admin"
        AuditLog.objects.create(
            organization=org or instance.employee.organization,
            employee=user if user and user.is_authenticated else None,
            employeeName=actor_name,
            action="Attendance Override",
            details=f"Overrode clock log #{instance.id} for {instance.employeeName} on {instance.date}."
        )

    def perform_destroy(self, instance):
        org = self.get_active_organization()
        if is_date_locked(org, instance.date):
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': f'Attendance for {instance.date.strftime("%B %Y")} is finalized and locked. Reopen the period to make changes.'})
        instance.is_deleted = True
        instance.save()


# --------------------------------------------------------------------------------
# AttendanceApprovalView: API endpoint for managers to approve or reject employee clock logs.
# --------------------------------------------------------------------------------
class AttendanceApprovalView(APIView):
    permission_classes = [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission]
    required_plan_feature = 'is_attendance_enabled'
    required_permission = ['attendance:admin', 'attendance:management_portal']

    ALLOWED_STATUSES = ['Approved', 'Late', 'Half Day', 'Absent', 'Pending Approval']

    def patch(self, request, pk):
        active_org = getattr(request, 'active_organization', None) or TenantContext.get_active_organization(request)
        if not active_org:
            return Response({'error': 'Attendance log not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            log = AttendanceLog.objects.filter(
                # Logs carry no company of their own, so only the employee's home company may decide on them.
                pk=pk, is_deleted=False, employee__organization=active_org
            ).get()
        except AttendanceLog.DoesNotExist:
            return Response({'error': 'Attendance log not found.'}, status=status.HTTP_404_NOT_FOUND)

        if is_date_locked(active_org, log.date):
            return Response({'error': f'Attendance for {log.date.strftime("%B %Y")} is finalized and locked. Reopen the period to make changes.'}, status=status.HTTP_400_BAD_REQUEST)

        new_status = request.data.get('status')
        if new_status not in self.ALLOWED_STATUSES:
            return Response(
                {'error': f"Invalid status. Choose from: {', '.join(self.ALLOWED_STATUSES)}"},
                status=status.HTTP_400_BAD_REQUEST
            )

        if new_status == 'Approved':
            # Attendance should not be approved immediately upon clock-in.
            # Must only be approved after clock-out or after scheduled shift end time.
            if log.clockOut is None and log.date == timezone.localdate():
                from attendance.models import Schedule
                schedule = Schedule.objects.filter(
                    organization=active_org,
                    designation=log.employee.designation,
                    is_deleted=False
                ).first() if getattr(log.employee, 'designation', None) else None
                shift_end = schedule.shiftEnd if schedule else "17:00"
                try:
                    now_time = timezone.localtime().time()
                    end_h, end_m = map(int, shift_end.split(':'))
                    from datetime import time as dt_time
                    shift_end_time = dt_time(hour=end_h, minute=end_m)
                    if now_time < shift_end_time:
                        return Response(
                            {'error': f"Attendance cannot be approved while shift is still in progress. Please approve after employee clocks out or after shift end time ({shift_end})."},
                            status=status.HTTP_400_BAD_REQUEST
                        )
                except Exception:
                    pass

        old_status = log.status
        log.status = new_status
        log.save()

        AuditLog.objects.create(
            organization=active_org,
            employee=request.user,
            employeeName=f"{request.user.first_name} {request.user.last_name}".strip() or request.user.email,
            action="Attendance Status Updated",
            details=f"Log #{pk} status changed from '{old_status}' to '{new_status}'."
        )

        return Response({
            'id': log.id,
            'status': log.status,
            'employeeName': log.employeeName,
            'message': f"Status updated to '{new_status}'.",
        }, status=status.HTTP_200_OK)


# --------------------------------------------------------------------------------
# HRAttendanceDashboardView: API view presenting global analytics of daily logs, leaves, and absents.
# --------------------------------------------------------------------------------
class HRAttendanceDashboardView(APIView):
    permission_classes = [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission]
    required_plan_feature = 'is_attendance_enabled'
    required_permission = ['attendance:admin', 'attendance:management_portal']

    def get(self, request):
        date_str = request.query_params.get('date')
        if date_str:
            try:
                today = datetime_date.fromisoformat(date_str)
            except ValueError:
                today = timezone.localdate()
        else:
            today = timezone.localdate()
        org = getattr(request, 'active_organization', None) or TenantContext.get_active_organization(request)
        if not org:
            return Response({'error': 'User does not belong to an organization.'}, status=status.HTTP_400_BAD_REQUEST)

        policy = get_attendance_policy(org, today)
        grace_minutes = policy.grace_period_minutes if policy else 15

        all_employees = Employee.objects.filter(organization=org, is_active=True).order_by('first_name', 'last_name')

        pending_list = []
        late_list = []
        on_leave_list = []
        absent_list = []
        needs_review_list = []
        present_count = 0
        half_day_count = 0

        for emp in all_employees:
            summary = get_daily_attendance_summary(emp, today, policy=policy)

            if summary['daily_status'] == 'Present':
                present_count += 1
            elif summary['daily_status'] == 'Half Day':
                half_day_count += 1

            if summary['daily_status'] in ['Absent', 'Not Started']:
                absent_list.append({
                    'id': emp.id,
                    'employeeName': summary['employee_name'],
                    'employeeDesignation': emp.designation or '',
                })

            if summary['is_late']:
                late_list.append({
                    'id': emp.id,
                    'employeeName': summary['employee_name'],
                    'employeeDesignation': emp.designation or '',
                    'clockIn': summary['first_clock_in'],
                    'minutesLate': summary['minutes_late'],
                    'shiftStart': summary['shift_start'],
                    'status': summary['daily_status'],
                })

            if summary['has_pending_approval']:
                pending_logs = AttendanceLog.objects.filter(
                    employee=emp, date=today, status='Pending Approval', is_deleted=False
                )
                for pl in pending_logs:
                    pending_list.append({
                        'id': pl.id,
                        'employeeId': emp.id,
                        'employeeName': summary['employee_name'],
                        'employeeDesignation': emp.designation or '',
                        'clockIn': pl.clockIn.isoformat() if pl.clockIn else None,
                        'clockOut': pl.clockOut.isoformat() if pl.clockOut else None,
                        'shiftEnd': summary.get('shift_end') or '17:00',
                        'status': 'Pending Approval',
                    })

            if summary['leave_fraction'] > 0 or summary['daily_status'] == 'Leave':
                on_leave_list.append({
                    'id': emp.id,
                    'employeeName': summary['employee_name'],
                    'employeeDesignation': emp.designation or '',
                    'leaveTypeName': summary['leave_type'] or 'Leave',
                    'dayType': 'Half Day' if summary['leave_fraction'] == 0.5 else 'Full Day',
                })

            if not summary['is_payroll_ready']:
                needs_review_list.append({
                    'id': emp.id,
                    'employeeName': summary['employee_name'],
                    'employeeDesignation': emp.designation or '',
                    'conflictReason': summary['conflict_reason'],
                    'requiresAdminResolution': summary['requires_admin_resolution'],
                    'hasPendingApproval': summary['has_pending_approval'],
                    'dailyStatus': summary['daily_status'],
                })

        return Response({
            'date': today.isoformat(),
            'grace_period_minutes': grace_minutes,
            'pending': pending_list,
            'late': late_list,
            'on_leave': on_leave_list,
            'absent': absent_list,
            'needs_review': needs_review_list,
            'summary': {
                'pendingCount': len(pending_list),
                'lateCount': len(late_list),
                'onLeaveCount': len(on_leave_list),
                'absentCount': len(absent_list),
                'needsReviewCount': len(needs_review_list),
                'presentCount': present_count,
                'halfDayCount': half_day_count,
            }
        }, status=status.HTTP_200_OK)








# ─── Helper functions ──────────────────────────────────────────────────────────

def get_nth_weekday_of_month(year, month, weekday_name, n):
    import calendar
    WEEKDAYS = {
        'monday': 0, 'tuesday': 1, 'wednesday': 2, 'thursday': 3,
        'friday': 4, 'saturday': 5, 'sunday': 6
    }
    target_weekday = WEEKDAYS.get(weekday_name.lower())
    if target_weekday is None:
        return None

    cal = calendar.Calendar()
    try:
        month_days = [d for d in cal.itermonthdates(year, month) if d.month == month]
    except Exception:
        return None
    matching_dates = [d for d in month_days if d.weekday() == target_weekday]

    if not matching_dates:
        return None

    if n == -1 or n == 'last' or str(n).lower() == 'last':
        return matching_dates[-1]

    try:
        idx = int(n) - 1
        if 0 <= idx < len(matching_dates):
            return matching_dates[idx]
    except (ValueError, TypeError):
        pass
    return None


def calculate_recurring_holidays(organization, start_year, end_year):
    import datetime as dt
    settings = organization.settings
    if not settings:
        return []

    weekly_offs = settings.default_weekly_holidays or []
    monthly_rules = settings.monthly_recurring_holidays or []
    yearly_rules = settings.yearly_recurring_holidays or []

    holidays = []
    mock_id = -1

    for year in range(start_year, end_year + 1):
        # 1. Weekly Holidays
        if weekly_offs:
            curr_date = dt.date(year, 1, 1)
            end_date = dt.date(year, 12, 31)
            while curr_date <= end_date:
                day_name = curr_date.strftime('%A')
                if day_name in weekly_offs:
                    holidays.append(Holiday(
                        id=mock_id,
                        organization=organization,
                        name=f"Weekly Off ({day_name})",
                        date=curr_date,
                        description=f"Standard weekly recurring off-day.",
                        banner=None
                    ))
                    mock_id -= 1
                curr_date += dt.timedelta(days=1)

        # 2. Monthly Recurring Holidays
        for rule in monthly_rules:
            week_num = rule.get('week_number')
            day_name = rule.get('day')
            if week_num is not None and day_name:
                for month in range(1, 13):
                    d = get_nth_weekday_of_month(year, month, day_name, week_num)
                    if d:
                        suffix = "th"
                        if week_num == 1: suffix = "st"
                        elif week_num == 2: suffix = "nd"
                        elif week_num == 3: suffix = "rd"
                        elif str(week_num).lower() == 'last' or week_num == -1: suffix = " Last"

                        rule_desc = f"{week_num}{suffix} {day_name} of Month" if isinstance(week_num, int) and week_num > 0 else f"Last {day_name} of Month"
                        holidays.append(Holiday(
                            id=mock_id,
                            organization=organization,
                            name=f"{rule_desc}",
                            date=d,
                            description=f"Monthly recurring holiday: {rule_desc}.",
                            banner=None
                        ))
                        mock_id -= 1

        # 3. Yearly Recurring Holidays
        for rule in yearly_rules:
            month = rule.get('month')
            day = rule.get('day')
            name = rule.get('name', 'Yearly Holiday')
            if month and day:
                try:
                    d = dt.date(year, int(month), int(day))
                    holidays.append(Holiday(
                        id=mock_id,
                        organization=organization,
                        name=name,
                        date=d,
                        description=f"Yearly recurring holiday: {name}.",
                        banner=None
                    ))
                    mock_id -= 1
                except ValueError:
                    pass

    return holidays


# ─── ViewSets ──────────────────────────────────────────────────────────────────



# --------------------------------------------------------------------------------
# HolidayViewSet: ViewSet managing public holiday calendars for tenant organizations.
# --------------------------------------------------------------------------------
class HolidayViewSet(ActionPermissionMixin, FilterMixinNew, TenantScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = Holiday.objects.all().order_by('date')
    serializer_class = HolidaySerializer
    filter_backends = [DjangoFilterBackend]
    filterset_class = HolidayFilter

    required_plan_feature = 'is_attendance_enabled'
    permission_classes_by_action = {
        'list': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'retrieve': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'create': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'update': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'partial_update': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'destroy': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
    }

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            self.required_permission = ['holidays:view', 'holidays:manage', 'attendance:staff']
        else:
            self.required_permission = ['holidays:manage']
        return super().get_permissions()


    def list(self, request, *args, **kwargs):
        import django.utils.timezone as dj_timezone

        # Get static holidays filtered by tenant and query params
        static_qs = self.filter_queryset(self.get_queryset())

        current_year = dj_timezone.now().year
        try:
            start_year = int(request.query_params.get('start_year', current_year - 1))
            end_year = int(request.query_params.get('end_year', current_year + 1))
        except ValueError:
            start_year = current_year - 1
            end_year = current_year + 1

        user = request.user
        active_org = getattr(request, 'active_organization', None) or (getattr(user, 'organization', None) if user and user.is_authenticated else None)
        dynamic_holidays = []
        if active_org:
            dynamic_holidays = calculate_recurring_holidays(active_org, start_year, end_year)

        # Merge: static holidays take precedence over dynamic ones on the same date
        merged = {}
        for h in dynamic_holidays:
            merged[h.date] = h

        for h in static_qs:
            merged[h.date] = h

        # Convert back to list and sort by date
        merged_list = sorted(merged.values(), key=lambda x: x.date)

        serializer = self.get_serializer(merged_list, many=True)
        return Response(serializer.data)

    def perform_create(self, serializer):
        user = self.request.user
        active_org = getattr(self.request, 'active_organization', None) or (getattr(user, 'organization', None) if user and user.is_authenticated else None)
        target_date = serializer.validated_data.get('date')
        if is_date_locked(active_org, target_date):
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': 'Holidays cannot be created for a finalized attendance period.'})
        super().perform_create(serializer)

    def perform_update(self, serializer):
        user = self.request.user
        active_org = getattr(self.request, 'active_organization', None) or (getattr(user, 'organization', None) if user and user.is_authenticated else None)
        orig_date = serializer.instance.date
        new_date = serializer.validated_data.get('date', orig_date)
        if is_date_locked(active_org, orig_date) or is_date_locked(active_org, new_date):
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': 'Holidays cannot be modified for a finalized attendance period.'})
        super().perform_update(serializer)

    def perform_destroy(self, instance):
        user = self.request.user
        active_org = getattr(self.request, 'active_organization', None) or (getattr(user, 'organization', None) if user and user.is_authenticated else None)
        if is_date_locked(active_org, instance.date):
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': 'Holidays cannot be deleted for a finalized attendance period.'})
        super().perform_destroy(instance)



# --------------------------------------------------------------------------------
# HolidaySettingsView: API view configuring recurring monthly and yearly holiday templates.
# --------------------------------------------------------------------------------
class HolidaySettingsView(APIView):
    permission_classes = [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission]
    required_plan_feature = 'is_attendance_enabled'
    required_permission = 'holidays:manage'

    def _get_active_org(self, request):
        from core.tenant import TenantContext
        try:
            active_org = TenantContext.get_active_organization(request)
        except Exception:
            active_org = getattr(request, 'active_organization', None)
        if not active_org and request.user and request.user.is_authenticated:
            active_org = getattr(request.user, 'organization', None)
        return active_org

    def get(self, request):
        active_org = self._get_active_org(request)
        if not active_org:
            return Response({"error": "User does not belong to an organization."}, status=status.HTTP_400_BAD_REQUEST)

        settings = active_org.settings
        if not settings:
            settings = OrgSettings.objects.create()
            active_org.settings = settings
            active_org.save()

        return Response({
            "default_weekly_holidays": settings.default_weekly_holidays,
            "monthly_recurring_holidays": settings.monthly_recurring_holidays,
            "yearly_recurring_holidays": settings.yearly_recurring_holidays,
        }, status=status.HTTP_200_OK)

    @method_decorator(permission_required('holidays:manage'))
    def patch(self, request):
        active_org = self._get_active_org(request)
        if not active_org:
            return Response({"error": "User does not belong to an organization."}, status=status.HTTP_400_BAD_REQUEST)

        settings = active_org.settings
        if not settings:
            settings = OrgSettings.objects.create()
            active_org.settings = settings
            active_org.save()


        data = request.data
        if 'default_weekly_holidays' in data:
            settings.default_weekly_holidays = data['default_weekly_holidays']
        if 'monthly_recurring_holidays' in data:
            settings.monthly_recurring_holidays = data['monthly_recurring_holidays']
        if 'yearly_recurring_holidays' in data:
            settings.yearly_recurring_holidays = data['yearly_recurring_holidays']

        settings.save()
        return Response({
            "default_weekly_holidays": settings.default_weekly_holidays,
            "monthly_recurring_holidays": settings.monthly_recurring_holidays,
            "yearly_recurring_holidays": settings.yearly_recurring_holidays,
        }, status=status.HTTP_200_OK)



# --------------------------------------------------------------------------------
# TemplateViewSet: ViewSet managing security role template profiles.
# --------------------------------------------------------------------------------
class TemplateViewSet(ActionPermissionMixin, FilterMixinNew, TenantScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = Template.objects.all().order_by('name')
    serializer_class = TemplateSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_class = TemplateFilter

    permission_classes_by_action = {
        'list': [permissions.IsAuthenticated, DRFCheckModePermission],
        'retrieve': [permissions.IsAuthenticated, DRFCheckModePermission],
        'create': [permissions.IsAuthenticated, DRFCheckModePermission, HasRequiredPermission],
        'update': [permissions.IsAuthenticated, DRFCheckModePermission, HasRequiredPermission],
        'partial_update': [permissions.IsAuthenticated, DRFCheckModePermission, HasRequiredPermission],
        'destroy': [permissions.IsAuthenticated, DRFCheckModePermission, HasRequiredPermission],
    }

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            self.required_permission = None
        else:
            self.required_permission = 'admin:templates'
        return super().get_permissions()

    def perform_create(self, serializer):
        org = self.get_active_organization()
        serializer.save(organization=org)


# --------------------------------------------------------------------------------
# OfficeLocationViewSet: ViewSet managing primary geofence latitude and longitude boundaries.
# --------------------------------------------------------------------------------
class OfficeLocationViewSet(ActionPermissionMixin, FilterMixinNew, TenantScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = OfficeLocation.objects.all().order_by('id')
    serializer_class = OfficeLocationSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_class = OfficeLocationFilter

    permission_classes_by_action = {
        'list': [permissions.IsAuthenticated, DRFCheckModePermission],
        'retrieve': [permissions.IsAuthenticated, DRFCheckModePermission],
        'create': [permissions.IsAuthenticated, DRFCheckModePermission, HasRequiredPermission],
        'update': [permissions.IsAuthenticated, DRFCheckModePermission, HasRequiredPermission],
        'partial_update': [permissions.IsAuthenticated, DRFCheckModePermission, HasRequiredPermission],
        'destroy': [permissions.IsAuthenticated, DRFCheckModePermission, HasRequiredPermission],
    }

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            self.required_permission = None
        else:
            self.required_permission = 'locations:manage'
        return super().get_permissions()




# --------------------------------------------------------------------------------
# ScheduleViewSet: ViewSet managing shift times mapped to specific roles.
# --------------------------------------------------------------------------------
class ScheduleViewSet(ActionPermissionMixin, FilterMixinNew, TenantScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = Schedule.objects.all().order_by('designation')
    serializer_class = ScheduleSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_class = ScheduleFilter

    required_plan_feature = 'is_attendance_enabled'
    permission_classes_by_action = {
        'list': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'retrieve': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'create': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'update': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'partial_update': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'destroy': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
    }

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            self.required_permission = ['attendance:staff', 'attendance:management_portal']
        else:
            self.required_permission = ['attendance:management_portal']
        return super().get_permissions()

    def perform_create(self, serializer):
        org = self.get_active_organization()
        serializer.save(organization=org)


# --------------------------------------------------------------------------------
# AttendancePolicyViewSet: ViewSet managing versioned organization attendance policies.
# --------------------------------------------------------------------------------
class AttendancePolicyViewSet(ActionPermissionMixin, FilterMixinNew, TenantScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = AttendancePolicy.objects.all().order_by('-effective_from')
    serializer_class = AttendancePolicySerializer

    required_plan_feature = 'is_attendance_enabled'
    permission_classes_by_action = {
        'list': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired],
        'retrieve': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired],
        'current_policy': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired],
        'create': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'update': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'partial_update': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'destroy': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
    }

    def get_permissions(self):
        if self.action in ['list', 'retrieve', 'current_policy'] and self.request.method == 'GET':
            self.required_permission = None
        else:
            self.required_permission = ['attendance:management_portal', 'attendance:admin']
        return super().get_permissions()

    @action(detail=False, methods=['get', 'post', 'put', 'patch'], url_path='current')
    def current_policy(self, request):
        org = self.get_active_organization()
        if not org:
            return Response({'error': 'User does not belong to an organization.'}, status=status.HTTP_400_BAD_REQUEST)

        if request.method in ['POST', 'PUT', 'PATCH']:
            policy, created = save_attendance_policy(org, request.data)
            serializer = self.get_serializer(policy)
            return Response({
                **serializer.data,
                'message': 'These attendance rules will apply from tomorrow.',
                'is_new_version': created
            }, status=status.HTTP_200_OK)

        policy = AttendancePolicy.objects.filter(
            organization=org,
            is_deleted=False
        ).order_by('-effective_from').first() or get_attendance_policy(org)
        serializer = self.get_serializer(policy)
        return Response(serializer.data, status=status.HTTP_200_OK)



# --------------------------------------------------------------------------------
# OrgSettingsViewSet: ViewSet managing branding logos and custom attendance validation tolerances.
# --------------------------------------------------------------------------------
class OrgSettingsViewSet(ActionPermissionMixin, viewsets.ModelViewSet):
    queryset = OrgSettings.objects.all()
    serializer_class = OrgSettingsSerializer

    permission_classes_by_action = {
        'list': [permissions.IsAuthenticated, DRFCheckModePermission],
        'retrieve': [permissions.IsAuthenticated, DRFCheckModePermission],
        'current_settings': [permissions.IsAuthenticated, DRFCheckModePermission],
        'create': [permissions.IsAuthenticated, DRFCheckModePermission, HasRequiredPermission],
        'update': [permissions.IsAuthenticated, DRFCheckModePermission, HasRequiredPermission],
        'partial_update': [permissions.IsAuthenticated, DRFCheckModePermission, HasRequiredPermission],
        'destroy': [permissions.IsAuthenticated, DRFCheckModePermission, HasRequiredPermission],
    }

    def get_permissions(self):
        if self.action in ['list', 'retrieve', 'current_settings'] and self.request.method == 'GET':
            self.required_permission = None
        else:
            self.required_permission = ['settings:branding', 'settings:billing', 'attendance:management_portal']
        return super().get_permissions()

    def get_object(self):
        user = self.request.user
        active_org = getattr(self.request, 'active_organization', None) or TenantContext.get_active_organization(self.request)
        if user.is_authenticated and active_org:
            if not active_org.settings:
                settings_obj = OrgSettings.objects.create()
                active_org.settings = settings_obj
                active_org.save()
            return active_org.settings
        # Always return the single OrgSettings object (create if not exists)
        obj, created = OrgSettings.objects.get_or_create(id=1)
        return obj

    def list(self, request, *args, **kwargs):
        instance = self.get_object()
        serializer = self.get_serializer(instance)
        return Response(serializer.data)

    @action(detail=False, methods=['get', 'put', 'patch'], url_path='current')
    def current_settings(self, request):
        from django.utils import timezone

        instance = self.get_object()

        superadmin = Employee.objects.filter(isSuperAdmin=True).first()
        if superadmin:
            sub = SubscriberAccount.objects.filter(email=superadmin.email, isActive=True).first()
            if sub and sub.expiresAt:
                delta = sub.expiresAt - timezone.now()
                instance.subscriptionDays = max(0, delta.days)

        if request.method in ['PUT', 'PATCH']:
            new_days = request.data.get('subscriptionDays')
            package_name = request.data.get('packageName')
            if (new_days is not None or package_name is not None) and superadmin:
                sub, created = SubscriberAccount.objects.get_or_create(
                    email=superadmin.email,
                    defaults={'packageName': 'Professional', 'isActive': True}
                )
                sub.isActive = True
                if new_days is not None:
                    sub.expiresAt = timezone.now() + timezone.timedelta(days=int(new_days))
                if package_name:
                    if SubscriptionPackage.objects.filter(name=package_name).exists():
                        sub.packageName = package_name
                sub.save()

            partial = request.method == 'PATCH'
            serializer = self.get_serializer(instance, data=request.data, partial=partial)
            serializer.is_valid(raise_exception=True)
            serializer.save()
            return Response(serializer.data)
        serializer = self.get_serializer(instance)
        return Response(serializer.data)


# --------------------------------------------------------------------------------
# AuditLogViewSet: ViewSet managing read-only access to employee operation audit trails.
# --------------------------------------------------------------------------------
class AuditLogViewSet(TenantScopedViewSetMixin, viewsets.ReadOnlyModelViewSet):
    queryset = AuditLog.objects.all().order_by('-createdAt', '-id')
    serializer_class = AuditLogSerializer
    permission_classes = [permissions.IsAuthenticated, DRFCheckModePermission, HasRequiredPermission]
    required_permission = ['audit_logs:view', 'attendance:admin', 'attendance:management_portal']

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        from core.decorators import has_fine_grained_permission
        is_admin_or_manager = (
            user.isSuperAdmin or
            getattr(user, 'is_superuser', False) or
            getattr(user, 'is_staff', False) or
            has_fine_grained_permission(user, ['audit_logs:view', 'attendance:admin', 'attendance:management_portal'])
        )
        if not is_admin_or_manager:
            qs = qs.filter(employee=user)
        else:
            employee_id = self.request.query_params.get('employee_id')
            action_type = self.request.query_params.get('action')
            date_str = self.request.query_params.get('date')
            org_id = self.request.query_params.get('organization_id')
            search_q = self.request.query_params.get('search')
            module_param = self.request.query_params.get('module')

            if org_id and self.get_active_organization() is None:
                qs = qs.filter(organization_id=org_id)
            if employee_id:
                qs = qs.filter(employee_id=employee_id)
            if action_type:
                qs = qs.filter(action=action_type)
            if date_str:
                try:
                    target_date = datetime.strptime(date_str, '%Y-%m-%d').date()
                    qs = qs.filter(createdAt__date=target_date)
                except ValueError:
                    pass
            if module_param == 'attendance':
                attendance_actions = [
                    'Clocked In', 'Clocked Out', 'Attendance Status Updated',
                    'Attendance Override', 'Attendance Period Finalized',
                    'Attendance Period Reopened', 'Clock-Out Attempt Rejected',
                    'Leave Applied', 'Leave Status Updated'
                ]
                qs = qs.filter(action__in=attendance_actions)
            if search_q:
                qs = qs.filter(
                    Q(action__icontains=search_q) |
                    Q(details__icontains=search_q) |
                    Q(employeeName__icontains=search_q) |
                    Q(employee__email__icontains=search_q) |
                    Q(employee__first_name__icontains=search_q) |
                    Q(employee__last_name__icontains=search_q)
                )
        return qs


# --------------------------------------------------------------------------------
# PermissionsConfigView: View to retrieve system authorization flag configuration registry.
# --------------------------------------------------------------------------------
class PermissionsConfigView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        try:
            data = load_modules()
            return Response(data, status=status.HTTP_200_OK)
        except Exception as e:
            return Response({"error": f"Config not found: {e}"}, status=status.HTTP_404_NOT_FOUND)


# Leaves and LeaveTypes Views



# --------------------------------------------------------------------------------
# LeaveTypeViewSet: ViewSet managing leave type configurations and restrictions.
# --------------------------------------------------------------------------------
class LeaveTypeViewSet(ActionPermissionMixin, FilterMixinNew, TenantScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = LeaveType.objects.all().order_by('-id')
    serializer_class = LeaveTypeSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_class = LeaveTypeFilter

    required_plan_feature = 'is_attendance_enabled'
    permission_classes_by_action = {
        'list': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'retrieve': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'create': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'update': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'partial_update': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
        'destroy': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, HasRequiredPermission],
    }

    def get_permissions(self):
        if self.action in ['list', 'retrieve']:
            self.required_permission = ['leaves:apply', 'leaves:manage']
        else:
            self.required_permission = ['leaves:manage']
        return super().get_permissions()

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        active_org = self.get_active_organization()
        if user.is_authenticated and active_org:
            org_qs = qs.filter(organization=active_org)
            if not org_qs.exists():
                # Clone the global leave types for this organization
                global_types = qs.filter(organization__isnull=True)
                cloned_map = {}
                for gt in global_types:
                    new_lt = LeaveType.objects.create(
                        name=gt.name,
                        description=gt.description,
                        limitPeriod=gt.limitPeriod,
                        maxLimit=gt.maxLimit,
                        restrictedDates=gt.restrictedDates,
                        carryForward=gt.carryForward,
                        maxCarryForward=gt.maxCarryForward,
                        status=gt.status,
                        minAdvanceDays=gt.minAdvanceDays,
                        organization=active_org
                    )
                    cloned_map[gt.id] = new_lt

                # Update existing Leaves of this organization to point to the cloned LeaveTypes
                leaves_to_update = Leave.objects.filter(employee__organization=active_org, is_deleted=False)
                for leave in leaves_to_update:
                    if leave.leaveType_id in cloned_map:
                        leave.leaveType = cloned_map[leave.leaveType_id]
                        leave.save()

                org_qs = qs.filter(organization=active_org)
            return org_qs.order_by('-id')
        return qs



# --------------------------------------------------------------------------------
# LeaveViewSet: ViewSet managing employee leave application requests.
# --------------------------------------------------------------------------------
class LeaveViewSet(ActionPermissionMixin, FilterMixinNew, TenantScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = Leave.objects.all().order_by('-id')
    serializer_class = LeaveSerializer
    filter_backends = [DjangoFilterBackend]
    filterset_class = LeaveFilter

    required_plan_feature = 'is_attendance_enabled'
    permission_classes_by_action = {
        'list': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, IsLeaveOwnerOrManager],
        'retrieve': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, IsLeaveOwnerOrManager],
        'create': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, IsLeaveOwnerOrManager],
        'update': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, IsLeaveOwnerOrManager],
        'partial_update': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, IsLeaveOwnerOrManager],
        'destroy': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, IsLeaveOwnerOrManager],
        'update_status': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired, IsLeaveOwnerOrManager],
    }

    def get_queryset(self):
        qs = super().get_queryset()
        user = self.request.user
        if user.is_authenticated:
            from core.decorators import has_fine_grained_permission
            if not has_fine_grained_permission(user, ['leaves:approve', 'leaves:manage']):
                qs = qs.filter(employee=user)
        return qs

    def get_permissions(self):
        return super().get_permissions()



    def _validate_new_leave(self, data, org, start_date, end_date):
        from rest_framework.exceptions import ValidationError, PermissionDenied
        from core.decorators import has_fine_grained_permission
        user = self.request.user
        employee, leave_type = data['employee'], data['leaveType']

        if employee != user:
            if not has_fine_grained_permission(user, ['leaves:approve', 'leaves:manage']):
                raise PermissionDenied('You can only apply for your own leave.')
            if not org or employee.organization_id != org.id:
                raise ValidationError({'detail': 'Employee not found in your organization.'})
        if leave_type.organization_id and (not org or leave_type.organization_id != org.id):
            raise ValidationError({'detail': 'Leave type not found in your organization.'})
        if end_date < start_date:
            raise ValidationError({'detail': 'End date cannot be before the start date.'})

        # Two half days may share a date. Anything else on the same dates is a double booking.
        booked = Leave.objects.filter(
            employee=employee, is_deleted=False, status__in=['Pending', 'Approved'],
            startDate__lte=end_date, endDate__gte=start_date,
        )
        is_half = 'half' in str(data.get('dayType', '')).lower()
        half_days = sum(1 for leave in booked if 'half' in str(leave.dayType).lower())
        if booked and not (is_half and half_days == len(booked) == 1):
            raise ValidationError({'detail': 'Leave is already booked for some of these dates.'})

    def perform_create(self, serializer):
        user = self.request.user
        org = self.get_active_organization()
        start_date = serializer.validated_data.get('startDate')
        end_date = serializer.validated_data.get('endDate', start_date)
        if is_date_range_locked(org, start_date, end_date):
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': 'Leave cannot be applied for a finalized attendance period.'})
        self._validate_new_leave(serializer.validated_data, org, start_date, end_date)
        from core.decorators import has_fine_grained_permission
        if has_fine_grained_permission(user, ['leaves:approve', 'leaves:manage']):
            leave = serializer.save()
        else:
            # Only an approver may decide on a request.
            leave = serializer.save(status='Pending')
        actor_name = f"{user.first_name} {user.last_name}".strip() or user.email
        AuditLog.objects.create(
            organization=org,
            employee=user,
            employeeName=actor_name,
            action="Leave Applied",
            details=f"Applied for {leave.leaveTypeName} leave from {leave.startDate} to {leave.endDate} ({leave.duration} days)."
        )

    def perform_update(self, serializer):
        org = self.get_active_organization()
        orig_start = serializer.instance.startDate
        orig_end = serializer.instance.endDate
        new_start = serializer.validated_data.get('startDate', orig_start)
        new_end = serializer.validated_data.get('endDate', orig_end)
        if is_date_range_locked(org, orig_start, orig_end) or is_date_range_locked(org, new_start, new_end):
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': 'Leave cannot be modified for a finalized attendance period.'})
        super().perform_update(serializer)

    def perform_destroy(self, instance):
        org = self.get_active_organization()
        if is_date_range_locked(org, instance.startDate, instance.endDate):
            from rest_framework.exceptions import ValidationError
            raise ValidationError({'detail': 'Leave cannot be deleted for a finalized attendance period.'})
        super().perform_destroy(instance)

    @action(detail=True, methods=['patch'], url_path='status')
    def update_status(self, request, pk=None):
        leave = self.get_object()
        user = self.request.user
        org = self.get_active_organization()
        if is_date_range_locked(org, leave.startDate, leave.endDate):
            return Response({'error': 'Leave status cannot be modified for a finalized attendance period.'}, status=status.HTTP_400_BAD_REQUEST)

        new_status = request.data.get('status')
        if new_status not in ['Approved', 'Rejected', 'Pending']:
            return Response({'error': 'Invalid status value'}, status=status.HTTP_400_BAD_REQUEST)
        leave.status = new_status
        leave.save()

        # Log status update
        actor_name = f"{user.first_name} {user.last_name}".strip() or user.email
        AuditLog.objects.create(
            organization=org,
            employee=user,
            employeeName=actor_name,
            action="Leave Status Updated",
            details=f"Updated leave request status for {leave.employeeName} to '{new_status}'."
        )

        # Send leave status update email to employee
        if leave.employee and leave.employee.email:
            try:
                from core.tasks import queue_and_send_email
                subject = f"Leave Request {new_status}: {leave.leaveTypeName}"
                body = (
                    f"Hi {leave.employee.first_name or 'there'},\n\n"
                    f"Your leave request for {leave.leaveTypeName} has been {new_status.lower()}.\n"
                    f"Details:\n"
                    f"Duration: {leave.startDate} to {leave.endDate} ({leave.duration} days)\n"
                    f"Reason: {leave.reason or 'No reason provided'}\n\n"
                    f"CubeLogs Portal"
                )
                queue_and_send_email(leave.employee.email, subject, body)
            except Exception as e:
                import logging
                logging.getLogger(__name__).error(f"Failed to send leave status email to employee: {e}")

        serializer = self.get_serializer(leave)
        return Response(serializer.data, status=status.HTTP_200_OK)


# --------------------------------------------------------------------------------
# DailyAttendanceSummaryView: Authoritative Daily Attendance Calculation API
# --------------------------------------------------------------------------------
class DailyAttendanceSummaryView(APIView):
    permission_classes = [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired]
    required_plan_feature = 'is_attendance_enabled'

    def get(self, request):
        user = request.user
        emp_id = request.query_params.get('employee_id')
        date_str = request.query_params.get('date')
        month_str = request.query_params.get('month')

        active_org = getattr(request, 'active_organization', None) or TenantContext.get_active_organization(request)
        if not active_org:
            return Response({'error': 'User does not belong to an organization.'}, status=status.HTTP_400_BAD_REQUEST)

        # Tenant-safe employee resolution
        if emp_id and str(emp_id) != str(user.id):
            emp = Employee.objects.filter(id=emp_id, organization=active_org, is_active=True).first()
            if not emp:
                return Response({'error': 'Employee not found in your organization.'}, status=status.HTTP_404_NOT_FOUND)
        else:
            emp = user

        if month_str:
            try:
                y, m = map(int, month_str.split('-'))
                summaries = get_monthly_attendance_summary(emp, y, m)
                return Response(summaries, status=status.HTTP_200_OK)
            except Exception as e:
                return Response({'error': f'Invalid month format. Expected YYYY-MM.'}, status=status.HTTP_400_BAD_REQUEST)

        if not date_str:
            target_date = timezone.localdate()
        else:
            try:
                target_date = datetime_date.fromisoformat(date_str)
            except Exception:
                return Response({'error': 'Invalid date format. Expected YYYY-MM-DD.'}, status=status.HTTP_400_BAD_REQUEST)

        summary = get_daily_attendance_summary(emp, target_date)
        return Response(summary, status=status.HTTP_200_OK)


# --------------------------------------------------------------------------------
# AttendancePeriodViewSet: Monthly Attendance Finalization, Validation, & Snapshots
# --------------------------------------------------------------------------------
class AttendancePeriodViewSet(ActionPermissionMixin, FilterMixinNew, TenantScopedViewSetMixin, viewsets.ModelViewSet):
    queryset = AttendancePeriod.objects.all().order_by('-year', '-month')
    serializer_class = AttendancePeriodSerializer
    permission_classes = [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired]
    required_plan_feature = 'is_attendance_enabled'

    permission_classes_by_action = {
        'list': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired],
        'retrieve': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired],
        'period_summary': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired],
        'snapshots': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired],
        'finalize': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired],
        'reopen': [permissions.IsAuthenticated, DRFCheckModePermission, DRFPlanPermissionRequired],
    }

    def get_queryset(self):
        qs = super().get_queryset().filter(is_deleted=False)
        active_org = self.get_active_organization()
        if self.request.user.is_authenticated and active_org:
            qs = qs.filter(organization=active_org)
        return qs

    @action(detail=False, methods=['get'], url_path='summary')
    def period_summary(self, request):
        """
        GET /api/attendance/periods/summary/?year=2026&month=8
        Returns period record, validation status, readiness counts, and blocking issues list.
        """
        year = request.query_params.get('year')
        month = request.query_params.get('month')
        if not year or not month:
            return Response({'error': 'year and month query parameters are required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            year = int(year)
            month = int(month)
        except ValueError:
            return Response({'error': 'Invalid year or month.'}, status=status.HTTP_400_BAD_REQUEST)

        org = self.get_active_organization()
        period = AttendancePeriod.objects.filter(
            organization=org,
            year=year,
            month=month,
            is_deleted=False
        ).first()

        validation = validate_attendance_period(org, year, month)

        period_data = AttendancePeriodSerializer(period).data if period else {
            'year': year,
            'month': month,
            'status': 'Draft',
            'current_revision': 0,
            'total_employees': validation['total_employees'],
            'payroll_ready_count': validation['payroll_ready_count'],
            'needs_review_count': validation['needs_review_count'],
            'finalized_at': None,
            'finalized_by': None,
            'finalized_by_name': None,
            'reopened_at': None,
            'reopened_by_name': None,
            'reopen_reason': None,
        }

        return Response({
            'period': period_data,
            'validation': {
                'is_clean': validation['is_clean'],
                'is_past_month': validation['is_past_month'],
                'total_employees': validation['total_employees'],
                'payroll_ready_count': validation['payroll_ready_count'],
                'needs_review_count': validation['needs_review_count'],
                'issues': validation['issues']
            }
        })

    @action(detail=False, methods=['post'], url_path='finalize')
    def finalize(self, request):
        """
        POST /api/attendance/periods/finalize/
        Body: { "year": 2026, "month": 7 }
        """
        from core.decorators import has_fine_grained_permission
        is_admin = has_fine_grained_permission(request.user, ['attendance:admin'])
        if not is_admin:
            return Response({'error': 'You do not have permission to finalize attendance periods.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = FinalizePeriodSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        year = serializer.validated_data['year']
        month = serializer.validated_data['month']

        org = self.get_active_organization()
        period = finalize_attendance_period(org, year, month, request.user)
        return Response(AttendancePeriodSerializer(period).data, status=status.HTTP_200_OK)

    @action(detail=False, methods=['post'], url_path='reopen')
    def reopen(self, request):
        """
        POST /api/attendance/periods/reopen/
        Body: { "year": 2026, "month": 7, "reason": "Corrected Alice overtime punch" }
        """
        from core.decorators import has_fine_grained_permission
        is_admin = has_fine_grained_permission(request.user, ['attendance:admin'])
        if not is_admin:
            return Response({'error': 'You do not have permission to reopen attendance periods.'}, status=status.HTTP_403_FORBIDDEN)

        serializer = ReopenPeriodSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        reason = serializer.validated_data['reason']

        year = request.data.get('year')
        month = request.data.get('month')

        if not year or not month:
            return Response({'error': 'year and month are required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            year = int(year)
            month = int(month)
        except ValueError:
            return Response({'error': 'Invalid year or month.'}, status=status.HTTP_400_BAD_REQUEST)

        org = self.get_active_organization()
        period = reopen_attendance_period(org, year, month, request.user, reason)
        return Response(AttendancePeriodSerializer(period).data, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='snapshots')
    def snapshots(self, request):
        """
        GET /api/attendance/periods/snapshots/?year=2026&month=7&revision=1
        Returns employee snapshots.
        """
        year = request.query_params.get('year')
        month = request.query_params.get('month')
        revision = request.query_params.get('revision')
        employee_id = request.query_params.get('employee_id')

        if not year or not month:
            return Response({'error': 'year and month query parameters are required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            year = int(year)
            month = int(month)
        except ValueError:
            return Response({'error': 'Invalid year or month.'}, status=status.HTTP_400_BAD_REQUEST)

        org = self.get_active_organization()
        period = AttendancePeriod.objects.filter(
            organization=org,
            year=year,
            month=month,
            is_deleted=False
        ).first()

        qs = AttendancePeriodEmployeeSnapshot.objects.none()
        if period:
            qs = AttendancePeriodEmployeeSnapshot.objects.filter(
                attendance_period=period,
                is_deleted=False
            )
            if revision:
                try:
                    rev_num = int(revision)
                    qs = qs.filter(revision=rev_num)
                except ValueError:
                    pass
            else:
                qs = qs.filter(is_current=True)

        user = request.user
        from core.decorators import has_fine_grained_permission
        can_view_all = has_fine_grained_permission(user, ['attendance:admin', 'attendance:management_portal'])
        if not can_view_all:
            qs = qs.filter(employee=user)
        elif employee_id:
            qs = qs.filter(employee_id=employee_id)

        if qs.exists():
            serializer = AttendancePeriodEmployeeSnapshotSerializer(qs, many=True)
            return Response(serializer.data, status=status.HTTP_200_OK)

        # Fallback for Draft / unfinalized periods: generate dynamic preview from validate_attendance_period
        try:
            validation = validate_attendance_period(org, year, month)
            preview_list = []
            for item in validation.get('employee_data', []):
                if not can_view_all and item['employee_id'] != user.id:
                    continue
                if employee_id and str(item['employee_id']) != str(employee_id):
                    continue
                totals = item.get('totals', {})
                preview_list.append({
                    'id': f"draft-{item['employee_id']}",
                    'employee': item['employee_id'],
                    'employee_name': item['employee_name'],
                    'designation': item['designation'],
                    'revision': 0,
                    'is_current': True,
                    'working_days': totals.get('working_days', 0),
                    'present_days': totals.get('present_days', 0),
                    'half_days': totals.get('half_days', 0),
                    'absent_days': totals.get('absent_days', 0),
                    'leave_days': totals.get('leave_days', 0),
                    'paid_leave_days': str(totals.get('paid_leave_days', 0.0)),
                    'unpaid_leave_days': str(totals.get('unpaid_leave_days', 0.0)),
                    'payable_attendance_units': totals.get('payable_attendance_units', 0.0),
                    'late_count': totals.get('late_count', 0),
                    'total_late_minutes': totals.get('total_late_minutes', 0),
                    'total_worked_minutes': totals.get('total_worked_minutes', 0),
                    'status': 'Draft'
                })
            return Response(preview_list, status=status.HTTP_200_OK)
        except Exception:
            return Response([], status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='yearly-summary')
    def yearly_summary(self, request):
        """
        GET /api/attendance/periods/yearly-summary/?year=2026
        Returns 12-month attendance matrix & annual totals for all active employees.
        """
        year = request.query_params.get('year')
        try:
            year = int(year) if year else timezone.localdate().year
        except ValueError:
            year = timezone.localdate().year

        org = self.get_active_organization()
        if not org:
            return Response([], status=status.HTTP_200_OK)

        user = request.user
        from core.decorators import has_fine_grained_permission
        can_view_all = has_fine_grained_permission(user, ['attendance:admin', 'attendance:management_portal'])

        active_employees = Employee.objects.filter(
            organization=org,
            is_active=True
        ).order_by('first_name', 'last_name')

        if not can_view_all:
            active_employees = active_employees.filter(id=user.id)

        snaps = AttendancePeriodEmployeeSnapshot.objects.filter(
            attendance_period__organization=org,
            attendance_period__year=year,
            attendance_period__is_deleted=False,
            is_deleted=False,
            is_current=True
        ).select_related('attendance_period', 'employee')

        snaps_by_emp = {}
        for s in snaps:
            m = s.attendance_period.month
            snaps_by_emp.setdefault(s.employee_id, {})[m] = s

        result = []
        for emp in active_employees:
            emp_snaps = snaps_by_emp.get(emp.id, {})
            emp_name = f"{emp.first_name} {emp.last_name}".strip() or emp.email
            
            months_data = []
            total_working = 0
            total_present = 0
            total_leave = 0
            total_absent = 0
            total_late = 0

            for m in range(1, 13):
                s = emp_snaps.get(m)
                if s:
                    working = s.working_days or 0
                    present = s.present_days or 0
                    leave = s.leave_days or 0
                    absent = s.absent_days or 0
                    late = s.late_count or 0
                    
                    total_working += working
                    total_present += present
                    total_leave += leave
                    total_absent += absent
                    total_late += late
                    rate = round((present / working * 100), 1) if working > 0 else 100.0

                    months_data.append({
                        'month': m,
                        'has_data': True,
                        'working_days': working,
                        'present_days': present,
                        'leave_days': leave,
                        'absent_days': absent,
                        'late_count': late,
                        'attendance_rate': rate,
                    })
                else:
                    months_data.append({
                        'month': m,
                        'has_data': False,
                        'working_days': 0,
                        'present_days': 0,
                        'leave_days': 0,
                        'absent_days': 0,
                        'late_count': 0,
                        'attendance_rate': None,
                    })

            annual_rate = round((total_present / total_working * 100), 1) if total_working > 0 else (100.0 if total_present > 0 else 0.0)

            result.append({
                'employee_id': emp.id,
                'employee_name': emp_name,
                'designation': emp.designation or '',
                'total_working_days': total_working,
                'total_present_days': total_present,
                'total_leave_days': total_leave,
                'total_absent_days': total_absent,
                'total_late_count': total_late,
                'annual_attendance_rate': annual_rate,
                'months': months_data
            })

        return Response(result, status=status.HTTP_200_OK)




# Misc backoffice HTML views
"""
api/views/misc.py — Backoffice HTML views and Stripe webhook
"""



# Backoffice views and webhook have been migrated to users/views.py and billing/views.py
