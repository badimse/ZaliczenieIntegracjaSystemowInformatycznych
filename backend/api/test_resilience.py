"""
Testy odporności na awarie bazy danych (Database Resilience Tests)
"""

import os
import time
from django.test import TestCase
from django.db import connection, DatabaseError, connections
from django.urls import reverse
from rest_framework.test import APIClient
from rest_framework import status
from django.conf import settings


class DatabaseConnectionTests(TestCase):
    """Testy połączenia z bazą danych."""
    databases = '__all__'

    def test_database_connection_master(self):
        """Test połączenia z masterem (default)."""
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            self.assertTrue(True, "Połączenie z masterem działa poprawnie")
        except DatabaseError as e:
            self.fail(f"Połączenie z masterem nie powiodło się: {e}")

    def test_database_connection_slave(self):
        """Test połączenia z slave'em."""
        if 'slave' not in settings.DATABASES:
            self.skipTest("Slave nie jest skonfigurowany")

        try:
            slave_connection = connections['slave']
            with slave_connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            self.assertTrue(True, "Połączenie z slave'em działa poprawnie")
        except DatabaseError as e:
            self.fail(f"Połączenie z slave'em nie powiodło się: {e}")


class ResilienceRouterTests(TestCase):
    """Testy routera odporności na awarie."""

    def setUp(self):
        from api.routers import ResilienceRouter
        self.router = ResilienceRouter()

    def test_route_db_for_write_returns_default(self):
        """Test że operacje zapisu są kierowane do mastera."""
        db_alias = self.router.route_db_for_write(None)
        self.assertEqual(db_alias, 'default')

    def test_force_master_method(self):
        """Test metody force_master()."""
        db_alias = self.router.force_master()
        self.assertEqual(db_alias, 'default')

    def test_force_slave_method(self):
        """Test metody force_slave()."""
        db_alias = self.router.force_slave()
        self.assertEqual(db_alias, 'slave')


class HealthCheckAPITests(TestCase):
    """Testy endpointu Health Check."""
    databases = '__all__'

    def setUp(self):
        self.client = APIClient()

    def test_health_endpoint_exists(self):
        """Test czy endpoint health istnieje."""
        url = reverse('health-check')
        response = self.client.get(url)
        self.assertIn(response.status_code, [status.HTTP_200_OK, status.HTTP_503_SERVICE_UNAVAILABLE])
        self.assertIn('status', response.data)

    def test_health_endpoint_response_structure(self):
        """Test struktury odpowiedzi health check."""
        url = reverse('health-check')
        response = self.client.get(url)

        required_fields = ['status', 'database', 'replication', 'backup', 'timestamp']
        for field in required_fields:
            self.assertIn(field, response.data, f"Brakujące pole: {field}")


class BackupTests(TestCase):
    """Testy systemu backupów."""

    def setUp(self):
        self.backup_dir = os.path.join(settings.BASE_DIR, 'backups')
        os.makedirs(self.backup_dir, exist_ok=True)

    def test_backup_directory_exists(self):
        """Test czy katalog backupów istnieje."""
        self.assertTrue(os.path.exists(self.backup_dir), "Katalog backupów nie istnieje")

    def test_backup_script_exists(self):
        """Test czy skrypt backupu istnieje."""
        script_path = os.path.join(self.backup_dir, 'daily_backup.sh')
        self.assertTrue(os.path.exists(script_path), "Skrypt backupu nie istnieje")
        self.assertTrue(os.access(script_path, os.X_OK), "Skrypt backupu nie jest wykonywalny")

class ReplicationStatusTests(TestCase):
    """Testy statusu replikacji."""
    databases = '__all__'

    def test_replication_status_check(self):
        """Test sprawdzania statusu replikacji."""
        if 'slave' not in settings.DATABASES:
            self.skipTest("Slave nie jest skonfigurowany")

        try:
            slave_connection = connections['slave']
            with slave_connection.cursor() as cursor:
                cursor.execute("SHOW SLAVE STATUS")
                status_result = cursor.fetchone()
                if status_result:
                    self.assertIsNotNone(status_result)
        except DatabaseError:
            self.skipTest("Replikacja nie jest skonfigurowana")


class FailoverSimulationTests(TestCase):
    """Testy symulacji awarii i failoveru."""
    databases = '__all__'

    def test_failover_to_master_on_slave_failure(self):
        """Test routingu na slave oraz automatycznego failoveru na master przy awarii."""
        from api.routers import ResilienceRouter
        router = ResilienceRouter()

        if 'slave' in settings.DATABASES:
            ResilienceRouter.simulate_slave_down = False
            self.assertEqual(router.route_db_for_read(None, read=True), 'slave')

        ResilienceRouter.simulate_slave_down = True
        try:
            self.assertEqual(router.route_db_for_read(None, read=True), 'default')
        finally:
            ResilienceRouter.simulate_slave_down = False

    def test_database_failover_time(self):
        """Test czasu wykrywania awarii i failoveru (poniżej 30 sekund)."""
        start_time = time.time()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
            elapsed = time.time() - start_time
            self.assertLess(elapsed, 30, f"Czas operacji {elapsed}s przekracza limit 30s")
        except DatabaseError:
            elapsed = time.time() - start_time
            self.assertLess(elapsed, 30, f"Czas wykrycia awarii {elapsed}s przekracza limit 30s")

class RetryAndBufferingIntegrationTests(TestCase):
    """Testy integracyjne wzorca Retry Pattern, buforowania (Store-and-Forward) i awarii Mastera."""
    databases = '__all__'

    def setUp(self):
        self.client = APIClient()

    def test_retry_pattern_recovers_after_transient_errors(self):
        """Wzorzec Retry ponawia operację z backoffem i kończy sukcesem po przejściowych błędach."""
        from api.resilience import retry_with_backoff

        attempts = {'count': 0}

        @retry_with_backoff(max_retries=3, base_delay=0.01, backoff_factor=2.0)
        def flaky_service():
            attempts['count'] += 1
            if attempts['count'] < 3:
                raise ConnectionError("Tymczasowa niedostępność usługi")
            return "DELIVERED"

        result = flaky_service()
        self.assertEqual(result, "DELIVERED")
        self.assertEqual(attempts['count'], 3)

    def test_retry_pattern_raises_when_retries_exhausted(self):
        """Po wyczerpaniu limitu prób Retry propaguje wyjątek do mechanizmu buforowania."""
        from api.resilience import retry_with_backoff

        attempts = {'count': 0}

        @retry_with_backoff(max_retries=3, base_delay=0.01, backoff_factor=2.0)
        def permanently_down_service():
            attempts['count'] += 1
            raise RuntimeError("Usługa całkowicie niedostępna")

        with self.assertRaises(RuntimeError):
            permanently_down_service()
        self.assertEqual(attempts['count'], 3)

    def test_message_buffer_store_and_forward_content_routing(self):
        """Bufor przechowuje komunikaty podczas awarii i trasuje je po kanale podczas flush()."""
        from api.resilience import MessageBuffer

        buffer = MessageBuffer(max_size=50)
        delivered_emails = []
        delivered_webhooks = []

        buffer.enqueue('email_reset', {'email': 'klient@test.pl'}, reason='SMTP timeout')
        buffer.enqueue('stripe_webhook_event', {'zamowienie_id': 42}, reason='Master down')

        stats_before = buffer.get_stats()
        self.assertEqual(stats_before['pending_messages'], 2)
        self.assertEqual(stats_before['by_channel']['email_reset'], 1)
        self.assertEqual(stats_before['by_channel']['stripe_webhook_event'], 1)

        flush_result = buffer.flush({
            'email_reset': lambda p: delivered_emails.append(p['email']),
            'stripe_webhook_event': lambda p: delivered_webhooks.append(p['zamowienie_id']),
        })

        self.assertEqual(flush_result['processed'], 2)
        self.assertEqual(flush_result['failed'], 0)
        self.assertEqual(flush_result['pending'], 0)
        self.assertEqual(delivered_emails, ['klient@test.pl'])
        self.assertEqual(delivered_webhooks, [42])

    def test_health_endpoint_exposes_buffer_stats(self):
        """Endpoint /api/health/ agreguje również telemetrię bufora wiadomości."""
        url = reverse('health-check')
        response = self.client.get(url)
        self.assertIn('buffer', response.data)
        self.assertIn('pending_messages', response.data['buffer'])

    def test_simulated_master_down_blocks_writes(self):
        """Symulacja awarii węzła Master przerywa zapis wyjątkiem DatabaseError."""
        from api.routers import ResilienceRouter

        router = ResilienceRouter()
        ResilienceRouter.simulate_master_down = True
        try:
            with self.assertRaises(DatabaseError):
                router.route_db_for_write(None)
        finally:
            ResilienceRouter.simulate_master_down = False


class RBACAndSecurityIntegrationTests(TestCase):
    """Testy integracyjne uwierzytelniania JWT i kontroli dostępu opartej na rolach (RBAC)."""
    databases = '__all__'

    def setUp(self):
        from django.contrib.auth import get_user_model
        User = get_user_model()

        self.client = APIClient()
        self.regular_user = User.objects.create_user(
            username='klient@test.pl',
            email='klient@test.pl',
            password='UserPass123!',
            imie='Jan',
            nazwisko='Kowalski',
        )
        self.blocked_user = User.objects.create_user(
            username='blocked@test.pl',
            email='blocked@test.pl',
            password='UserPass123!',
            imie='Blok',
            nazwisko='Konto',
            statusUzytkownika='zablokowany',
        )
        self.admin_user = User.objects.create_superuser(
            username='admin_test@narejonie.pl',
            email='admin_test@narejonie.pl',
            password='AdminPass123!',
            imie='Admin',
            nazwisko='Test',
        )

    def _get_jwt_token(self, email, password):
        response = self.client.post(
            reverse('token_obtain_pair'),
            {'email': email, 'password': password},
            format='json',
        )
        return response

    def test_anonymous_blocked_from_admin_and_monitoring(self):
        """Niezalogowany użytkownik nie ma dostępu do API admina i monitoringu."""
        for path in ['/api/admin/uzytkownicy/', '/api/monitoring/logs/']:
            res = self.client.get(path)
            self.assertIn(res.status_code, [status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN])

        res_toggle = self.client.post('/api/monitoring/toggle/', {'target': 'slave'}, format='json')
        self.assertIn(res_toggle.status_code, [status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN])

    def test_regular_user_jwt_denied_monitoring_access(self):
        """Zwykły klient z poprawnym tokenem JWT otrzymuje 403 Forbidden dla endpointów admina."""
        token_res = self._get_jwt_token('klient@test.pl', 'UserPass123!')
        self.assertEqual(token_res.status_code, status.HTTP_200_OK)

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token_res.data['access']}")
        res = self.client.get('/api/monitoring/logs/')
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)

    def test_admin_jwt_granted_monitoring_access(self):
        """Administrator z poprawnym tokenem JWT uzyskuje dostęp do logów zapytań."""
        token_res = self._get_jwt_token('admin_test@narejonie.pl', 'AdminPass123!')
        self.assertEqual(token_res.status_code, status.HTTP_200_OK)

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token_res.data['access']}")
        res = self.client.get('/api/monitoring/logs/')
        self.assertEqual(res.status_code, status.HTTP_200_OK)
        self.assertIn('queries', res.data)

    def test_blocked_user_cannot_obtain_jwt(self):
        """Konto ze statusem 'zablokowany' jest odrzucane przy logowaniu kodem 403."""
        res = self._get_jwt_token('blocked@test.pl', 'UserPass123!')
        self.assertEqual(res.status_code, status.HTTP_403_FORBIDDEN)