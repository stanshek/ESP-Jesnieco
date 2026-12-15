"""No network or live user data. Verify fixed status selectors and subprocess arguments."""
import json
import unittest
from unittest.mock import patch
import system_status as st


class StatusTests(unittest.TestCase):
    def test_topic_scope(self):
        self.assertTrue(st.is_status({}))
        for topic in st.TOPICS:
            self.assertTrue(st.is_status({'topic':topic}))
        for args in ({'topic':'other'}, {'path':'/'}, {'topic':['disk']}, None,
                     {'topic':'cpu','command':'uptime'}):
            self.assertFalse(st.is_status(args))
            self.assertIn('error',json.loads(st.status(args)))

    def test_fixed_exec_only(self):
        with patch.object(st.subprocess,'run') as run:
            run.return_value.stdout='Darwin\n'
            for cmd in ['uname -s','/usr/bin/uname -s']:
                result=json.loads(st.terminal_status({'command':cmd,'timeout':30}))
                self.assertEqual(result['output'],'Darwin')
                self.assertEqual(run.call_args.args[0],('/usr/bin/uname','-s'))
                self.assertFalse(run.call_args.kwargs.get('shell',False))
                self.assertEqual(run.call_args.kwargs['cwd'],'/')
            for cmd in ('uptime; date','uname -s && date','df -h / > /tmp/test',
                        'date -s 10','uname -s\n','./uname -s','env','/tmp/uptime'):
                self.assertIn('error',json.loads(st.terminal_status({'command':cmd})))
            for key,value in [('background',True),('workdir','/tmp'),('env',{}),('pty',True)]:
                self.assertIsNone(st.fixed_command({'command':'uptime',key:value}))
            self.assertEqual(run.call_count,2)

    def test_status_failure_never_invokes_shell_fallback(self):
        with patch.object(st.subprocess,'run',side_effect=OSError) as run:
            self.assertEqual(json.loads(st.terminal_status({'command':'uptime'}))['exit_code'],1)
            self.assertEqual(run.call_count,1)
