import unittest
from unittest.mock import MagicMock

from run_lee_held_lead_bridge import execute


class HeldLeadBridgeTests(unittest.TestCase):
    def test_dry_run_is_read_only_and_never_invokes_mutation(self):
        conn=MagicMock()
        cur=conn.cursor.return_value.__enter__.return_value
        cur.fetchall.return_value=[('HOLD_CURRENT_TAX_EVIDENCE',12)]
        result=execute(conn)
        conn.set_session.assert_called_once_with(isolation_level='REPEATABLE READ',readonly=True)
        self.assertTrue(result['dry_run'])
        self.assertEqual(result['reasons']['HOLD_CURRENT_TAX_EVIDENCE'],12)
        self.assertEqual(cur.execute.call_count,1)
        conn.commit.assert_not_called()
        conn.rollback.assert_called_once()

    def test_authorized_path_uses_local_flags_and_commits_only_held_result(self):
        conn=MagicMock()
        cur=conn.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value=({'created_held':1,'outreach_sent':0,'crm_exports':0},)
        result=execute(conn,True,25)
        conn.set_session.assert_called_once_with(isolation_level='REPEATABLE READ',readonly=False)
        self.assertEqual(result['created_held'],1)
        conn.commit.assert_called_once()
        conn.rollback.assert_not_called()
        self.assertEqual(cur.execute.call_args.args[1],(25,))

    def test_database_failure_rolls_back(self):
        conn=MagicMock()
        conn.cursor.return_value.__enter__.return_value.execute.side_effect=RuntimeError('fixture')
        with self.assertRaises(RuntimeError):
            execute(conn,True)
        conn.commit.assert_not_called()
        conn.rollback.assert_called_once()

    def test_invalid_limits_do_not_open_a_transaction(self):
        for limit in (0,1001,True,None,'100'):
            conn=MagicMock()
            with self.assertRaises(ValueError):
                execute(conn,True,limit)
            conn.set_session.assert_not_called()


if __name__=='__main__':
    unittest.main()
