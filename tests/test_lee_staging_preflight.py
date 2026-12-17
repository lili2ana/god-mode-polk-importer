import unittest
from contextlib import redirect_stderr
from io import StringIO
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import psycopg2

import check_lee_staging_preflight as preflight


PASSWORD = 'fixture-password'
DSN = f'postgresql://postgres.{preflight.PROJECT}:{PASSWORD}@{preflight.POOLER_HOST}:6543/postgres'
SESSION = ('postgres', 'postgres', 'postgres', 'repeatable read', 'on', None, 42, '3:3:')
RESTRICTED_ROLE = [('postgres', False, False, False, False)]
HELPER_CALL = f'SELECT {preflight.GUARD_SIGNATURES[0]}'
GUARDED_BODY = 'BEGIN PERFORM god_mode_ops.require_db_writes_enabled(); RETURN; END;'
ROUTINES = [
    (signature, body, True)
    for signature, body in zip(preflight.GUARD_SIGNATURES, [preflight.GUARD_BODY] + [GUARDED_BODY] * 5)
]


class GuardResponse(psycopg2.Error):
    def __init__(self, sqlstate, message):
        self.sqlstate = sqlstate
        self.message = message

    @property
    def pgcode(self):
        return self.sqlstate

    @property
    def diag(self):
        return SimpleNamespace(message_primary=self.message)


class StagingPreflightTests(unittest.TestCase):
    def test_dsn_requires_pinned_pooler_and_project_database_user(self):
        preflight.validate_dsn(DSN)
        preflight.validate_dsn(f'{DSN}?sslmode=verify-full')
        bad_urls = (
            DSN.replace(preflight.POOLER_HOST, 'other.pooler.supabase.com'),
            DSN.replace(preflight.POOLER_HOST, f'{preflight.POOLER_HOST},other.example'),
            DSN.replace(f'postgres.{preflight.PROJECT}', 'postgres'),
            DSN.replace('postgres.', 'service_role.'),
            DSN.replace(':6543', ':5433'),
            DSN.removesuffix('/postgres') + '/otherdb',
            DSN.replace(f':{PASSWORD}', ''),
        )
        for index, dsn in enumerate(bad_urls):
            with self.subTest(index=index), self.assertRaises(preflight.PreflightError):
                preflight.validate_dsn(dsn)

    def test_dsn_rejects_connection_overrides(self):
        for option in ('sslmode=disable', 'hostaddr=192.0.2.1', 'service=alternate',
                       'options=-c%20role%3Dother', 'sslrootcert=untrusted.pem'):
            with self.subTest(option=option), self.assertRaises(preflight.PreflightError):
                preflight.validate_dsn(f'{DSN}?{option}')

    def test_connection_error_output_omits_dsn_and_server_detail(self):
        output = StringIO()
        with (
            patch.object(preflight, 'os', SimpleNamespace(environ={
                'STAGING_SUPABASE_DB_URL': DSN,
                'PGSSLROOTCERT': 'synthetic-ca.pem',
            })),
            patch.object(preflight.psycopg2, 'connect',
                         side_effect=psycopg2.OperationalError(f'Connection rejected for {DSN}')) as connect,
            redirect_stderr(output),
        ):
            self.assertEqual(preflight.main(), 2)
        self.assertEqual(output.getvalue(), 'BLOCKED: staging authentication or TLS connection failed\n')
        self.assertEqual(connect.call_args.kwargs['sslmode'], 'verify-full')

    def test_role_read_only_snapshot_and_privileges_fail_before_guard_probe(self):
        cases = (
            ('effective role', ('postgres', 'service_role', *SESSION[2:]), SESSION, RESTRICTED_ROLE),
            ('session role', (*SESSION[:2], 'pooler', *SESSION[3:]), SESSION, RESTRICTED_ROLE),
            ('isolation', (*SESSION[:3], 'read committed', *SESSION[4:]), SESSION, RESTRICTED_ROLE),
            ('read only', (*SESSION[:4], 'off', *SESSION[5:]), SESSION, RESTRICTED_ROLE),
            ('enabled guard', (*SESSION[:5], '1', *SESSION[6:]), SESSION, RESTRICTED_ROLE),
            ('privileges', SESSION, SESSION, [('postgres', False, True, False, False)]),
            ('backend drift', SESSION, (*SESSION[:6], 43, SESSION[7]), RESTRICTED_ROLE),
            ('snapshot drift', SESSION, (*SESSION[:7], '4:4:'), RESTRICTED_ROLE),
        )
        for name, initial, next_read, roles in cases:
            with self.subTest(name=name):
                conn = MagicMock()
                cursor = conn.cursor.return_value.__enter__.return_value
                cursor.fetchone.side_effect = [initial, next_read]
                cursor.fetchall.return_value = roles

                with self.assertRaises(preflight.PreflightError):
                    preflight.check_transaction(conn)

                executed = [statement.args[0] for statement in cursor.execute.call_args_list]
                self.assertEqual(executed[0], 'BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY')
                self.assertEqual(executed[-1], 'ROLLBACK')
                self.assertNotIn(preflight.GUARD_SQL, executed)
                self.assertNotIn(HELPER_CALL, executed)

    def test_catalog_drift_or_missing_execute_privilege_prevents_helper_invocation(self):
        signature, body, _ = ROUTINES[-1]
        cases = (
            ('missing routine', [*ROUTINES[:-1], (signature, None, None)], 'missing or inaccessible'),
            ('denied execute', [*ROUTINES[:-1], (signature, body, False)], 'missing or inaccessible'),
            ('changed helper', [(ROUTINES[0][0], GUARDED_BODY, True), *ROUTINES[1:]], 'definition is unexpected'),
            ('unguarded routine', [*ROUTINES[:-1], (signature, 'BEGIN RETURN; END;', True)],
             'lacks the expected write guard entry'),
        )
        for name, routines, detail in cases:
            with self.subTest(name=name):
                conn = MagicMock()
                cursor = conn.cursor.return_value.__enter__.return_value
                cursor.fetchone.side_effect = [SESSION, SESSION]
                cursor.fetchall.side_effect = [RESTRICTED_ROLE, routines]

                with self.assertRaisesRegex(preflight.PreflightError, detail):
                    preflight.check_transaction(conn)

                self.assertEqual(cursor.execute.call_args, call('ROLLBACK'))
                self.assertNotIn(call(HELPER_CALL), cursor.execute.call_args_list)

    def test_catalog_checks_five_routines_and_invokes_only_canonical_helper(self):
        conn = MagicMock()
        cursor = conn.cursor.return_value.__enter__.return_value
        cursor.fetchone.side_effect = [SESSION, SESSION]
        cursor.fetchall.side_effect = [RESTRICTED_ROLE, ROUTINES]

        def execute(sql, params=None):
            if sql == HELPER_CALL:
                raise GuardResponse('55000', 'Database writes are currently disabled')

        cursor.execute.side_effect = execute
        preflight.check_transaction(conn)

        self.assertTrue(conn.autocommit)
        self.assertEqual(cursor.execute.call_args_list, [
            call('BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY'),
            call(preflight.SESSION_SQL), call(preflight.ROLE_SQL), call(preflight.SESSION_SQL),
            call(preflight.GUARD_SQL, (list(preflight.GUARD_SIGNATURES),)),
            call(HELPER_CALL), call('ROLLBACK'),
        ])

    def test_guard_must_raise_expected_sqlstate_and_message(self):
        expected_message = 'Database writes are currently disabled'
        cases = (
            ('unexpected state', GuardResponse('25006', expected_message), 'unexpected result'),
            ('unexpected message', GuardResponse('55000', PASSWORD), 'unexpected result'),
            ('successful execution', None, 'did not block execution'),
        )
        for name, response, detail in cases:
            with self.subTest(name=name):
                conn = MagicMock()
                cursor = conn.cursor.return_value.__enter__.return_value
                cursor.fetchone.side_effect = [SESSION, SESSION]
                cursor.fetchall.side_effect = [RESTRICTED_ROLE, ROUTINES]

                def execute(sql, params=None):
                    if sql == HELPER_CALL and response is not None:
                        raise response

                cursor.execute.side_effect = execute
                with self.assertRaisesRegex(preflight.PreflightError, detail) as error:
                    preflight.check_transaction(conn)

                self.assertNotIn(PASSWORD, str(error.exception))
                self.assertEqual(cursor.execute.call_args, call('ROLLBACK'))
