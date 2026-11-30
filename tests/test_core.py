"""Basic API smoke tests; run with: python -m unittest discover -s tests"""
import unittest

class ProjectContractTests(unittest.TestCase):
    def test_env_template_has_required_integrations(self):
        from pathlib import Path
        env = Path('.env.example').read_text(encoding='utf-8')
        for key in ('AI_PROVIDER=', 'HERMES_BASE_URL=', 'VISION_MODEL=', 'LMSTUDIO_BASE_URL='):
            self.assertIn(key, env)

    def test_mcp_tools_are_bounded(self):
        from pathlib import Path
        source = Path('mcp_server/server.py').read_text(encoding='utf-8')
        self.assertIn('def camera_status', source)
        self.assertIn('def camera_snapshot', source)
        self.assertNotIn('os.system(', source)
        self.assertNotIn('subprocess.', source)

if __name__ == '__main__':
    unittest.main()
