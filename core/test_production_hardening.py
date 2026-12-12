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
