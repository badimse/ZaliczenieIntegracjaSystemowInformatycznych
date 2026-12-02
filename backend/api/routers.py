from django.conf import settings
from django.db import connections, DatabaseError
import logging
import datetime
import time

logger = logging.getLogger(__name__)


class ResilienceRouter:
    # Flagi do symulacji awarii z poziomu panelu
    simulate_master_down = False
    simulate_slave_down = False

    # Historia zapytań do podglądu na żywo
    query_log = []

    # Content-Based Routing: modele katalogowe (odczyt z repliki SLAVE).
    # Modele transakcyjne i auth (User, Koszyk, Zamowienie, Platnosc) pozostają na MASTER,
    # aby uniknąć problemów spójności (Read-Your-Writes) przy opóźnieniu replikacji.
    READ_REPLICA_MODELS = {'produkt', 'rozmiarproduktu', 'opinia'}

    # Parametry wzorca Retry Pattern przed przełączeniem (failover)
    SLAVE_HEALTH_RETRIES = 2
    SLAVE_RETRY_DELAY = 0.05

    @classmethod
    def log_query(cls, db_name, query_type):
        entry = {
            'time': datetime.datetime.now().strftime('%H:%M:%S.%f')[:-3],
            'database': db_name,
            'type': query_type
        }
        cls.query_log.insert(0, entry)
        if len(cls.query_log) > 20:  # trzymaj 20 ostatnich zapytań
            cls.query_log.pop()

    # --- Standardowy interfejs Django DATABASE_ROUTERS ---

    def db_for_read(self, model, **hints):
        """Automatyczny routing odczytów wywoływany przez Django ORM."""
        if model is not None and model._meta.model_name not in self.READ_REPLICA_MODELS:
            return 'default'
        return self.route_db_for_read(model, using='slave', **hints)

    def db_for_write(self, model, **hints):
        """Automatyczny routing zapisów wywoływany przez Django ORM."""
        return self.route_db_for_write(model, **hints)

    def allow_relation(self, obj1, obj2, **hints):
        """Zezwala na relacje między obiektami z Mastera i zsynchronizowanego Slave'a."""
        db_set = {'default', 'slave'}
        if obj1._state.db in db_set and obj2._state.db in db_set:
            return True
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        """Migracje schematu wykonywane wyłącznie na węźle Master."""
        return db == 'default'

    # --- Logika routingu, Retry i Failover (zachowana kompatybilność z testami) ---

    def route_db_for_write(self, model, **hints):
        if self.simulate_master_down:
            self.log_query('MASTER (AWARIA - zapis zablokowany)', 'WRITE')
            raise DatabaseError("AWARIA MASTER: Zapis zablokowany!")
        self.log_query('MASTER (Zapis)', 'WRITE')
        return 'default'

    def route_db_for_read(self, model, using='slave', **hints):
        if using == 'default' or hints.get('read') is False:
            return 'default'

        if 'slave' not in settings.DATABASES or self.simulate_slave_down:
            print("🔴 [FAILOVER] Baza SLAVE jest niedostępna! Przekierowuję odczyt na MASTER.")
            self.log_query('MASTER (Fallback - Slave niedostępny)', 'READ')
            return 'default'

        last_error = None
        for attempt in range(1, self.SLAVE_HEALTH_RETRIES + 1):
            try:
                slave_connection = connections['slave']
                with slave_connection.cursor() as cursor:
                    cursor.execute("SELECT 1")

                print("🟢 [ROUTING] Odczyt obsłużony przez bazę SLAVE (Replika).")
                self.log_query('SLAVE (Replika)', 'READ')
                return 'slave'
            except Exception as e:
                last_error = e
                logger.warning(
                    f"[RETRY] Próba {attempt}/{self.SLAVE_HEALTH_RETRIES} połączenia ze SLAVE nie powiodła się: {e}"
                )
                if attempt < self.SLAVE_HEALTH_RETRIES:
                    time.sleep(self.SLAVE_RETRY_DELAY)

        print(f"🔴 [FAILOVER] Błąd połączenia ze Slave po {self.SLAVE_HEALTH_RETRIES} próbach ({last_error})! Przełączam na MASTER.")
        self.log_query('MASTER (Fallback - Błąd Slave)', 'READ')
        return 'default'

    @staticmethod
    def force_master():
        return 'default'

    @staticmethod
    def force_slave():
        return 'slave'

    @staticmethod
    def get_database_status():
        status = {
            'master': {'available': False, 'error': None},
            'slave': {'available': False, 'error': None}
        }
        try:
            master_conn = connections['default']
            with master_conn.cursor() as cursor:
                cursor.execute("SELECT 1")
            status['master']['available'] = True
        except DatabaseError as e:
            status['master']['error'] = str(e)

        if 'slave' in settings.DATABASES:
            try:
                slave_conn = connections['slave']
                with slave_conn.cursor() as cursor:
                    cursor.execute("SELECT 1")
                status['slave']['available'] = True
            except DatabaseError as e:
                status['slave']['error'] = str(e)
        return status