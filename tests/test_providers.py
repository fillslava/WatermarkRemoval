from pathlib import Path
import sys
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cleaner import DocumentError
import providers


class ProviderTests(unittest.TestCase):
    def test_cloud_requires_explicit_opt_in(self):
        for provider in ['codex', 'claude', 'ollama_cloud']:
            with self.subTest(provider=provider), patch.object(providers, 'executable', return_value='tool'), self.assertRaises(DocumentError):
                providers.validate_options(provider, 'model', False)

    def test_cloud_alias_is_rejected_in_local_mode(self):
        for info in [{'remote_host':'https://ollama.com', 'capabilities':['completion']}, {'remote_model':'remote', 'capabilities':['completion']}]:
            with patch.object(providers, '_http', return_value=info), self.assertRaises(DocumentError):
                providers.validate_options('ollama_local', 'innocent-alias', False)

    def test_local_embedding_rejected_and_completion_allowed(self):
        with patch.object(providers, '_http', return_value={'capabilities':['embedding']}), self.assertRaises(DocumentError):
            providers.validate_options('ollama_local', 'embed', False)
        with patch.object(providers, '_http', return_value={'capabilities':['completion']}):
            providers.validate_options('ollama_local', 'writer', False)

    def test_discovery_excludes_embedding_and_separates_cloud(self):
        def response(path, payload=None):
            if path == '/api/tags':
                return {'models':[{'name':'embed'}, {'name':'writer'}, {'name':'alias'}]}
            return {'capabilities':['embedding']} if payload['model'] == 'embed' else {'capabilities':['completion'], **({'remote_model':'cloud-model'} if payload['model'] == 'alias' else {})}
        with patch.object(providers, '_http', side_effect=response):
            value = providers.discover()
        self.assertEqual(value['local_models'], ['writer'])
        self.assertEqual(value['cloud_models'], ['alias'])

    def test_model_flags_cannot_be_injected(self):
        for model in ['--dangerously-skip-permissions', 'name --flag', 'name\ncmd', '$(malicious)']:
            with self.subTest(model=model), self.assertRaises(DocumentError):
                providers.validate_options('codex', model, True)

    def test_codex_uses_ephemeral_readonly_isolated_call(self):
        def run(command, prompt, folder, control, env=None):
            self.assertIn('--ignore-user-config', command)
            self.assertIn('--ephemeral', command)
            self.assertEqual(command[command.index('--sandbox') + 1], 'read-only')
            self.assertIn('shell_tool', command)
            self.assertIn('hooks', command)
            self.assertNotIn('PRIVATE TEXT', command)
            self.assertEqual(prompt, 'PRIVATE TEXT')
            Path(command[command.index('--output-last-message') + 1]).write_text('{"paragraphs":[]}', encoding='utf-8')
        with patch.object(providers, '_run', side_effect=run), patch.object(providers, 'executable', return_value='codex.exe'):
            self.assertEqual(providers.generate('codex', '', 'PRIVATE TEXT', providers.RunControl()), '{"paragraphs":[]}')

    def test_claude_disables_tools_and_reads_structured_output(self):
        def run(command, prompt, folder, control, env=None):
            self.assertIn('--safe-mode', command)
            self.assertEqual(command[command.index('--tools') + 1], '')
            self.assertIn('--no-session-persistence', command)
            self.assertIn('--strict-mcp-config', command)
            self.assertNotIn('PRIVATE TEXT', command)
            return '{"is_error":false,"structured_output":{"paragraphs":[]}}'
        with patch.object(providers, '_run', side_effect=run), patch.object(providers, 'executable', return_value='claude.exe'):
            self.assertEqual(providers.generate('claude', '', 'PRIVATE TEXT', providers.RunControl()), {'paragraphs':[]})

    def test_cancelled_request_does_not_start_provider(self):
        control = providers.RunControl(); control.event.set()
        with patch.object(providers, '_http') as call, self.assertRaises(providers.Cancelled):
            providers.generate('ollama_local', 'writer', 'prompt', control)
        call.assert_not_called()

    def test_claude_json_account_error_is_actionable_and_sanitized(self):
        process = Mock(returncode=1)
        process.communicate.return_value = (b'{"is_error":true,"result":"You have hit your weekly limit PRIVATE"}', b'')
        with patch.object(providers.subprocess, 'Popen', return_value=process):
            with self.assertRaisesRegex(DocumentError, "usage limit") as error:
                providers._run(['claude'], 'private prompt', '.', providers.RunControl())
        self.assertNotIn('PRIVATE', str(error.exception))

    def test_invalid_provider_shape_fails_cleanly(self):
        with self.assertRaises(DocumentError):
            providers.validate_options({}, '', True)
        with self.assertRaises(DocumentError):
            providers.validate_options('codex', '', True, [])


if __name__ == '__main__':
    unittest.main()
