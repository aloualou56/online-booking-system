from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import RequestFactory, TestCase
from django.urls import reverse

from .security import safe_next_url, MAX_OTP_ATTEMPTS

User = get_user_model()


class AccountSwitchTests(TestCase):
    """Matching e-mail/phone must not be enough to enter another account."""

    def setUp(self):
        cache.clear()
        self.victim = User.objects.create_user(
            username='victim-pro', password='Victim-Pass-987', role='professional',
            email='owner@example.com', phone='2100000000', is_approved=True,
        )
        self.attacker = User.objects.create_user(
            username='attacker', password='Attacker-Pass-123', role='customer',
            email='owner@example.com', phone='2100000000',
        )
        self.client.force_login(self.attacker)
        self.url = reverse('accounts:perform_account_switch', args=[self.victim.id])

    def test_switch_without_password_is_rejected(self):
        self.client.post(self.url, {})
        self.assertEqual(int(self.client.session['_auth_user_id']), self.attacker.id)

    def test_switch_with_wrong_password_is_rejected(self):
        self.client.post(self.url, {'password': 'Attacker-Pass-123'})
        self.assertEqual(int(self.client.session['_auth_user_id']), self.attacker.id)

    def test_switch_with_target_password_works(self):
        self.client.post(self.url, {'password': 'Victim-Pass-987'})
        self.assertEqual(int(self.client.session['_auth_user_id']), self.victim.id)


class OtpBruteForceTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='otp-user', password='Some-Pass-123', role='customer')

    def test_otp_is_burned_after_too_many_wrong_attempts(self):
        otp = self.user.generate_otp()
        wrong = '000000' if otp != '000000' else '111111'
        for _ in range(MAX_OTP_ATTEMPTS):
            self.assertFalse(self.user.verify_otp(wrong))
        self.user.refresh_from_db()
        self.assertIsNone(self.user.email_otp)
        self.assertFalse(self.user.verify_otp(otp))

    def test_correct_otp_still_works(self):
        otp = self.user.generate_otp()
        self.assertTrue(self.user.verify_otp(otp))


class LoginThrottleTests(TestCase):
    def setUp(self):
        cache.clear()
        User.objects.create_user(username='throttled', password='Right-Pass-123', role='customer')

    def test_login_blocked_after_repeated_failures(self):
        url = reverse('accounts:login')
        for _ in range(10):
            self.client.post(url, {'username': 'throttled', 'password': 'wrong'})
        self.client.post(url, {'username': 'throttled', 'password': 'Right-Pass-123'})
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_login_ignores_external_next(self):
        url = reverse('accounts:login') + '?next=//evil.example/phish'
        response = self.client.post(url, {'username': 'throttled', 'password': 'Right-Pass-123'})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn('evil.example', response.url)


class SafeNextUrlTests(TestCase):
    def test_rejects_other_hosts(self):
        request = RequestFactory().get('/')
        self.assertIsNone(safe_next_url(request, 'https://evil.example/'))
        self.assertIsNone(safe_next_url(request, '//evil.example/'))
        self.assertEqual(safe_next_url(request, '/accounts/profile/'), '/accounts/profile/')
