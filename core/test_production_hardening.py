import hashlib
from decimal import Decimal

from django.core.signing import TimestampSigner
from django.test import TestCase
from rest_framework.test import APIClient

from company.models import Lead, Testimonial
from core.models import Organization, OrgSettings
from subscribers.models import Wallet
from users.models import Employee, OrganizationMembership


class ProductionHardeningTests(TestCase):
    def setUp(self):
        self.settings_a = OrgSettings.objects.create()
        self.settings_b = OrgSettings.objects.create()
        self.org_a = Organization.objects.create(name='Alpha Co', subdomain='alpha-co', settings=self.settings_a)
        self.org_b = Organization.objects.create(name='Bravo Co', subdomain='bravo-co', settings=self.settings_b)

        self.admin_a = Employee.objects.create_user(
            email='admin-a@alpha.test',
            password='ValidPass123!',
            isSuperAdmin=True,
            organization=self.org_a,
            first_name='Ada',
            last_name='Alpha',
        )
        self.admin_b = Employee.objects.create_user(
            email='admin-b@bravo.test',
            password='ValidPass123!',
            isSuperAdmin=True,
            organization=self.org_b,
            first_name='Bea',
            last_name='Bravo',
        )
        self.platform = Employee.objects.create_user(
            email='platform@cubelogs.test',
            password='ValidPass123!',
            isSuperAdmin=True,
            is_superuser=True,
            is_staff=True,
        )
        OrganizationMembership.objects.create(user=self.admin_a, organization=self.org_a, is_active_in_org=True)
        OrganizationMembership.objects.create(user=self.admin_b, organization=self.org_b, is_active_in_org=True)

        self.wallet_a = Wallet.objects.create(employee=self.admin_a, organization=self.org_a, balance=Decimal('10.00'))
        self.wallet_b = Wallet.objects.create(employee=self.admin_b, organization=self.org_b, balance=Decimal('99.00'))
        self.client = APIClient()

    def test_tenant_admin_cannot_list_or_delete_other_companies(self):
        self.client.force_authenticate(user=self.admin_a)
        listing = self.client.get('/api/backoffice/organizations/')
        self.assertEqual(listing.status_code, 403)

        deleted = self.client.delete(f'/api/backoffice/organizations/{self.org_b.id}/')
        self.assertEqual(deleted.status_code, 403)
        self.assertTrue(Organization.objects.filter(id=self.org_b.id).exists())

        self.client.force_authenticate(user=self.platform)
        allowed = self.client.get('/api/backoffice/organizations/')
        self.assertEqual(allowed.status_code, 200)

    def test_tenant_admin_cannot_edit_wallet_balance_or_see_other_tenant(self):
        self.client.force_authenticate(user=self.admin_a)
        own = self.client.patch(f'/api/wallet/{self.wallet_a.id}/', {'balance': '999999.00'}, format='json')
        self.assertEqual(own.status_code, 405)
        self.wallet_a.refresh_from_db()
        self.assertEqual(self.wallet_a.balance, Decimal('10.00'))

        other = self.client.get(f'/api/wallet/{self.wallet_b.id}/')
        self.assertEqual(other.status_code, 404)

    def test_public_lead_cannot_set_workflow_fields_and_tenant_cannot_read_leads(self):
        created = self.client.post('/api/leads/public/', {
            'name': 'Prospect',
            'email': 'prospect@example.com',
            'companyName': 'Prospect Co',
            'message': 'Hello',
            'status': 'Closed',
            'is_read': True,
        }, format='json')
        self.assertEqual(created.status_code, 201)
        self.assertNotIn('status', created.data)
        lead = Lead.objects.get(email='prospect@example.com')
        self.assertEqual(lead.status, 'New')
        self.assertFalse(lead.is_read)

        self.client.force_authenticate(user=self.admin_a)
        listing = self.client.get('/api/leads/')
        self.assertEqual(listing.status_code, 403)

    def test_public_testimonial_cannot_self_approve(self):
        created = self.client.post('/api/testimonials/', {
            'author_name': 'Pat',
            'author_title': 'Buyer',
            'text': 'Helpful product',
            'stars': 5,
            'is_approved': True,
        }, format='json')
        self.assertEqual(created.status_code, 201)
        saved = Testimonial.objects.get(author_name='Pat')
        self.assertFalse(saved.is_approved)

    def test_password_reset_rejects_weak_passwords(self):
        signer = TimestampSigner(salt='password-reset')
        fingerprint = hashlib.sha256(self.admin_a.password.encode('utf-8')).hexdigest()[:16]
        token = signer.sign(f'{self.admin_a.id}:{fingerprint}')
        response = self.client.post('/api/auth/password-reset/confirm/', {
            'token': token,
            'password': '123',
            'passwordConfirm': '123',
        }, format='json')
        self.assertEqual(response.status_code, 400)
        self.admin_a.refresh_from_db()
        self.assertTrue(self.admin_a.check_password('ValidPass123!'))

    def test_backoffice_login_rejects_external_redirect(self):
        response = self.client.post(
            '/backoffice/login/?next=https://evil.example/phish',
            {'username': 'platform@cubelogs.test', 'password': 'ValidPass123!'},
        )
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('evil.example', response['Location'])

    def test_private_media_is_not_world_readable(self):
        response = self.client.get('/media/payroll/secret.pdf')
        self.assertEqual(response.status_code, 403)

    def test_health_endpoint(self):
        response = self.client.get('/api/health/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['database'], 'ok')

    def test_tenant_admin_cannot_move_employee_to_another_company(self):
        self.client.force_authenticate(user=self.admin_a)
        response = self.client.patch(
            f'/api/employees/{self.admin_a.id}/',
            {'organization': self.org_b.id},
            format='json',
        )
        self.assertEqual(response.status_code, 400)
        self.admin_a.refresh_from_db()
        self.assertEqual(self.admin_a.organization_id, self.org_a.id)

    def test_public_lead_cannot_take_over_an_existing_account(self):
        response = self.client.post('/api/leads/public/', {
            'name': 'Intruder',
            'email': 'admin-a@alpha.test',
            'message': 'Please reset this account',
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.admin_a.refresh_from_db()
        self.assertTrue(self.admin_a.check_password('ValidPass123!'))
        self.assertEqual(self.admin_a.organization_id, self.org_a.id)
        self.assertFalse(self.admin_a.is_superuser)

    def test_tenant_admin_cannot_create_global_packages(self):
        self.client.force_authenticate(user=self.admin_a)
        response = self.client.post('/api/packages/', {
            'name': 'Tenant Injected Plan',
            'price': '1.00',
        }, format='json')
        self.assertEqual(response.status_code, 403)

    def _add_to_company_a(self, email):
        self.client.force_authenticate(user=self.admin_a)
        return self.client.post('/api/v1/employees/', {
            'email': email, 'first_name': 'Changed', 'last_name': 'Name', 'designation': 'Developer',
        }, format='json')

    def test_adding_someone_from_another_company_does_not_take_over_their_account(self):
        self.admin_b.account_number = '123456789'
        self.admin_b.save()
        added = self._add_to_company_a(self.admin_b.email)
        self.assertEqual(added.status_code, 201)
        self.assertIsNone(added.data['account_number'])

        url = f'/api/v1/employees/{self.admin_b.id}/'
        for change in (
            {'password': 'Attacker#98765'}, {'email': 'attacker@alpha.test'}, {'username': 'attacker'},
            {'is_active': False}, {'account_number': '999'},
        ):
            self.assertEqual(self.client.patch(url, change, format='json').status_code, 400, change)

        # Company A can still manage its own side of the relationship.
        self.assertEqual(self.client.patch(url, {'designation': 'Lead'}, format='json').status_code, 200)
        self.assertEqual(
            OrganizationMembership.objects.get(user=self.admin_b, organization=self.org_a).designation, 'Lead')

        self.admin_b.refresh_from_db()
        self.assertTrue(self.admin_b.check_password('ValidPass123!'))
        self.assertEqual(self.admin_b.email, 'admin-b@bravo.test')
        self.assertEqual(self.admin_b.first_name, 'Bea')
        self.assertEqual(self.admin_b.organization_id, self.org_b.id)
        self.assertTrue(self.admin_b.isSuperAdmin)

    def test_operator_account_cannot_be_added_to_a_company(self):
        self.assertEqual(self._add_to_company_a(self.platform.email).status_code, 400)
        self.platform.refresh_from_db()
        self.assertIsNone(self.platform.organization_id)
        self.assertTrue(self.platform.check_password('ValidPass123!'))

    def test_bulk_upload_does_not_reset_existing_passwords(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from users.models import Role
        Role.objects.create(name='Developer', slug='developer-x', organization=self.org_a)
        rows = f'name,email,phone,designation\nX Y,{self.admin_b.email},,Developer\nX Y,{self.platform.email},,Developer\n'
        self.client.force_authenticate(user=self.admin_a)
        response = self.client.post('/api/v1/employees/bulk-upload/', {
            'file': SimpleUploadedFile('staff.csv', rows.encode(), content_type='text/csv'),
        }, format='multipart')
        self.assertLess(response.status_code, 300, response.data)
        self.assertTrue(OrganizationMembership.objects.filter(user=self.admin_b, organization=self.org_a).exists())
        self.assertFalse(OrganizationMembership.objects.filter(user=self.platform).exists())
        for user, name in ((self.admin_b, 'Bea'), (self.platform, self.platform.first_name)):
            user.refresh_from_db()
            self.assertTrue(user.check_password('ValidPass123!'))
            self.assertEqual(user.first_name, name)

    def test_former_employee_moves_without_old_admin_rights(self):
        OrganizationMembership.objects.filter(user=self.admin_b).update(is_active_in_org=False)
        self.assertEqual(self._add_to_company_a(self.admin_b.email).status_code, 201)
        self.admin_b.refresh_from_db()
        self.assertEqual(self.admin_b.organization_id, self.org_a.id)
        self.assertFalse(self.admin_b.isSuperAdmin)
        self.assertTrue(self.admin_b.check_password('ValidPass123!'))
        # Their earlier company is still on record, so sign-in details stay theirs.
        url = f'/api/v1/employees/{self.admin_b.id}/'
        self.assertEqual(self.client.patch(url, {'password': 'Attacker#98765'}, format='json').status_code, 400)

    def test_company_cannot_decide_on_attendance_from_another_company(self):
        from django.utils import timezone
        from attendance.models import AttendanceLog
        self.settings_a.is_attendance_enabled = True
        self.settings_a.save()
        self._add_to_company_a(self.admin_b.email)
        log = AttendanceLog.objects.create(
            employee=self.admin_b, date=timezone.localdate(), clockOut=timezone.now(), status='Pending Approval')
        response = self.client.patch(f'/api/attendance/approve/{log.id}/', {'status': 'Absent'}, format='json')
        self.assertEqual(response.status_code, 404)

    def test_person_who_left_home_company_signs_in_to_their_other_one(self):
        from users.api.v1.services import UserService
        self._add_to_company_a(self.admin_b.email)
        OrganizationMembership.objects.filter(user=self.admin_b, organization=self.org_b).update(is_active_in_org=False)
        self.admin_b.refresh_from_db()
        self.assertEqual(UserService.get_tokens_for_user(self.admin_b)['active_org_id'], self.org_a.id)

    def _staff(self, email, org):
        user = Employee.objects.create_user(email=email, password='ValidPass123!', organization=org)
        OrganizationMembership.objects.create(user=user, organization=org, is_active_in_org=True)
        return user

    def test_leave_requests_cannot_be_forged_or_double_booked(self):
        from attendance.models import Leave, LeaveType
        self.settings_a.is_attendance_enabled = True
        self.settings_a.save()
        staff, colleague = self._staff('staff@alpha.test', self.org_a), self._staff('mate@alpha.test', self.org_a)
        kind = LeaveType.objects.create(name='Casual', organization=self.org_a)
        foreign_kind = LeaveType.objects.create(name='Other', organization=self.org_b)
        body = {
            'employee': staff.id, 'employeeName': 'Staff', 'leaveType': kind.id, 'leaveTypeName': 'Casual',
            'startDate': '2027-02-02', 'endDate': '2027-02-03', 'status': 'Approved',
        }

        def apply(**changes):
            return self.client.post('/api/v1/leaves/', {**body, **changes}, format='json')

        self.client.force_authenticate(user=staff)
        first = apply()
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(Leave.objects.get(id=first.data['id']).status, 'Pending')
        self.assertEqual(apply(startDate='2027-02-03').status_code, 400)
        self.assertEqual(apply(employee=colleague.id).status_code, 403)
        self.assertEqual(apply(leaveType=foreign_kind.id, startDate='2027-04-01', endDate='2027-04-01').status_code, 400)
        self.assertEqual(apply(startDate='2027-03-05', endDate='2027-03-01').status_code, 400)
        half = {'startDate': '2027-05-04', 'endDate': '2027-05-04', 'dayType': 'Half Day'}
        self.assertEqual([apply(**half).status_code for _ in range(3)], [201, 201, 400])

        self.client.force_authenticate(user=self.admin_a)
        self.assertEqual(apply(employee=colleague.id).status_code, 201)
        self.assertEqual(apply(employee=self.admin_b.id).status_code, 400)

    def test_former_employee_loses_access_at_once(self):
        staff = self._staff('leaver@alpha.test', self.org_a)
        credentials = {'email': staff.email, 'password': 'ValidPass123!'}
        access = self.client.post('/api/v1/auth/login/', credentials, format='json').data['access']
        bearer = {'HTTP_AUTHORIZATION': f'Bearer {access}'}
        self.assertEqual(self.client.get('/api/v1/auth/me/', **bearer).status_code, 200)
        OrganizationMembership.objects.filter(user=staff).update(is_active_in_org=False)
        self.assertEqual(self.client.get('/api/v1/auth/me/', **bearer).status_code, 401)
        self.assertEqual(self.client.post('/api/v1/auth/login/', credentials, format='json').status_code, 403)

    def test_final_salary_can_be_set_for_someone_who_left(self):
        import datetime
        from payroll.services import assign_or_revise_salary_structure
        staff = self._staff('last-pay@alpha.test', self.org_a)
        OrganizationMembership.objects.filter(user=staff).update(is_active_in_org=False)
        self.assertIsNotNone(assign_or_revise_salary_structure(
            employee=staff, organization=self.org_a, effective_from=datetime.date(2026, 1, 1),
            created_by=self.admin_a, compensation_type='DAILY', daily_rate=Decimal('1000')))
