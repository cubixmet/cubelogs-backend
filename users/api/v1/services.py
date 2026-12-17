# --------------------------------------------------------------------------------
#       Users Services
# --------------------------------------------------------------------------------

# STANDARD LIBRARY
import logging

# DJANGO
from django.conf import settings
from django.core.signing import TimestampSigner
from django.template.loader import render_to_string

# THIRD PARTY

# APPLICATION SPECIFIC
from core.tasks import EmailService

logger = logging.getLogger(__name__)


class UserService:
    @staticmethod
    def derive_employee_employment_access(status, lwd, is_active):
        """
        Single canonical truth helper to derive whether an employee has active employment access
        to an organization based on HR status, last working date, and global auth state.
        Returns True if actively employed; False if employment has ended or account is deactivated.
        """
        from django.utils import timezone
        today = timezone.now().date()

        if status == 'Deactivated' or not is_active:
            return False
        elif status in ['Resigned', 'Terminated']:
            if lwd is None or lwd <= today:
                return False
            else:  # lwd > today (serving notice period)
                return True
        return True

    @staticmethod
    def classify_employee_creation(email, target_org):
        """
        Centralized helper to classify employee creation intent into one of 4 cases:
        - ('NEW_GLOBAL_USER', None)
        - ('SAME_ORG_EXISTING', existing_employee)
        - ('OTHER_ORG_ACTIVE', existing_employee)
        - ('OTHER_ORG_EXITED', existing_employee)
        """
        from users.models import Employee

        if not email:
            return 'NEW_GLOBAL_USER', None

        email_clean = email.strip().lower()
        existing = (
            Employee.objects.filter(email__iexact=email_clean).first()
            or Employee.objects.filter(username__iexact=email_clean).first()
        )
        if not existing:
            return 'NEW_GLOBAL_USER', None

        target_org_id = target_org.id if target_org else None
        existing_org_id = existing.organization_id

        if existing_org_id == target_org_id:
            return 'SAME_ORG_EXISTING', existing

        has_access = UserService.derive_employee_employment_access(
            existing.employment_status,
            existing.last_working_date,
            existing.is_active
        )

        if not has_access:
            return 'OTHER_ORG_EXITED', existing
        else:
            return 'OTHER_ORG_ACTIVE', existing

    @staticmethod
    def is_platform_account(employee):
        """Operator accounts sit outside every company and are never managed by a company admin."""
        return bool(employee.is_superuser or (employee.isSuperAdmin and employee.organization_id is None))

    @staticmethod
    def company_access_has_ended(user):
        """
        True for people whose every company has ended their membership.
        Accounts with no membership rows (operators, older accounts) are not affected.
        """
        if user.is_superuser or not user.organization_id:
            return False
        states = list(user.memberships.values_list('is_active_in_org', 'is_deleted'))
        return bool(states) and not any(active and not deleted for active, deleted in states)

    @staticmethod
    def belongs_to_other_company(employee, org):
        """True when the account has, or ever had, a place in a company other than org."""
        org_id = org.id if org else None
        if employee.organization_id and employee.organization_id != org_id:
            return True
        return employee.memberships.exclude(organization_id=org_id).exists()

    @staticmethod
    def adopt_existing_account(employee, org):
        """
        Prepares an existing account for joining org. Never changes its password.
        Someone still employed elsewhere keeps that company as their home and only gains a
        membership (returns False). Someone who has left is moved to org (returns True).
        The caller saves the employee.
        """
        home_is_elsewhere = bool(employee.organization_id and employee.organization_id != org.id)
        if home_is_elsewhere and not employee.memberships.filter(organization_id=employee.organization_id).exists():
            # Older accounts may have no membership row. Record it before anything moves.
            UserService.sync_employee_shadow_membership(employee)

        if employee.memberships.filter(is_active_in_org=True, is_deleted=False).exclude(organization=org).exists():
            return False

        if home_is_elsewhere:
            # Admin rights and roles granted by the previous company do not carry over.
            employee.isSuperAdmin = False
            if employee.role and employee.role.organization_id not in (None, org.id):
                employee.role = None
                employee.role_name = 'Employee'
        employee.organization = org
        employee.employment_status = 'Active'
        employee.last_working_date = None
        employee.is_active = True
        return True

    @staticmethod
    def sync_employee_shadow_membership(employee):
        """
        Phase 2A Shadow Synchronization Helper:
        Ensures that whenever an Employee is created or transferred in Phase 1 runtime,
        a corresponding OrganizationMembership shadow record is created or updated.
        Does NOT alter legacy Employee runtime source-of-truth.
        """
        if not employee or not employee.organization:
            return None

        from users.models import OrganizationMembership

        is_active_in_org = UserService.derive_employee_employment_access(
            employee.employment_status,
            employee.last_working_date,
            employee.is_active
        )

        # Safe role assignment: Ensure role belongs to current organization or is a system role
        role_to_assign = employee.role
        if role_to_assign and not (role_to_assign.organization_id == employee.organization_id or role_to_assign.is_system_role):
            role_to_assign = None

        membership, _ = OrganizationMembership.objects.update_or_create(
            user=employee,
            organization=employee.organization,
            defaults={
                'employee_code': employee.employee_code,
                'department': employee.department or '',
                'designation': employee.designation,
                'role': role_to_assign,
                'employment_status': employee.employment_status,
                'joining_date': employee.joining_date,
                'last_working_date': employee.last_working_date,
                'is_active_in_org': is_active_in_org,
            }
        )
        return membership

    @staticmethod
    def get_tokens_for_user(user, active_membership=None):
        """
        Phase 2C Token Generator:
        Generates RefreshToken and AccessToken for user with additive claims:
        - active_org_id
        - membership_id
        Preserves global user_id in refresh token for global identity.
        """
        from rest_framework_simplejwt.tokens import RefreshToken
        from core.tenant import TenantContext

        refresh = RefreshToken.for_user(user)

        if active_membership is None:
            fake_req = type('Req', (), {'user': user, 'is_authenticated': True})()
            active_membership = TenantContext.get_active_membership(fake_req)
            if active_membership is None and user.organization_id:
                # Left their home company but still employed by another one.
                active_membership = user.memberships.filter(
                    is_active_in_org=True, is_deleted=False
                ).select_related('organization', 'role').order_by('id').first()

        if active_membership:
            refresh['active_org_id'] = active_membership.organization_id
            refresh['membership_id'] = active_membership.id
            access_token = refresh.access_token
            access_token['active_org_id'] = active_membership.organization_id
            access_token['membership_id'] = active_membership.id
        else:
            refresh['active_org_id'] = getattr(user, 'organization_id', None)
            refresh['membership_id'] = None
            access_token = refresh.access_token
            access_token['active_org_id'] = getattr(user, 'organization_id', None)
            access_token['membership_id'] = None

        return refresh

    @staticmethod
    def send_welcome_email(employee, raw_password=None, synchronous=False):
        """Send a standard welcome email to an existing employee joining a new organization."""
        if not employee.email:
            return

        login_token = TimestampSigner(salt='auto-login').sign(str(employee.id))
        frontend_url = settings.FRONTEND_URL
        dashboard_url = f"{frontend_url}/login/verify?token={login_token}"

        password_val = raw_password if raw_password else "Use your existing password"
        subject = "Welcome to CubeLogs - Access Your Dashboard"

        html_content = render_to_string(
            "emails/employee/welcome.html",
            {
                "employee_name": employee.first_name or 'User',
                "dashboard_url": dashboard_url,
                "email": employee.email,
                "password": password_val,
                "product_support_email": settings.SUPPORT_EMAIL,
                "product_website": settings.COMPANY_WEBSITE,
                "product_company_name": settings.COMPANY_NAME,
            }
        )
        EmailService.send_transactional_email(employee.email, subject, html_content, 'WELCOME', password=raw_password, synchronous=synchronous)

    @staticmethod
    def send_admin_onboarding_email(employee, raw_password, synchronous=False):
        """
        Send a magic-login welcome email for admin-created accounts.
        Includes a one-click login link and a revoke link.
        """
        login_token = TimestampSigner(salt='auto-login').sign(str(employee.id))
        revoke_token = TimestampSigner(salt='revoke-registration').sign(str(employee.id))

        frontend_url = settings.FRONTEND_URL
        magic_login_url = f"{frontend_url}/login/verify?token={login_token}"
        revoke_url = f"{frontend_url}/revoke?token={revoke_token}"

        password_val = raw_password if raw_password else "Use your existing password"
        subject = 'Welcome to CubeLogs - Your Login Credentials'

        html_message = render_to_string(
            "emails/employee/admin_onboarding.html",
            {
                "magic_login_url": magic_login_url,
                "email": employee.email,
                "password": password_val,
                "revoke_url": revoke_url,
                "product_support_email": settings.SUPPORT_EMAIL,
                "product_website": settings.COMPANY_WEBSITE,
                "product_company_name": settings.COMPANY_NAME,
            }
        )
        EmailService.send_transactional_email(employee.email, subject, html_message, 'WELCOME', raw_password, synchronous=synchronous)
