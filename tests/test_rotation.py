import unittest
from unittest.mock import Mock

from rotate_token import replace_token


class RotationTests(unittest.TestCase):
    def test_preserve_config(self):
        config = "MAIL_KEY=keep\nBOT_TOKEN=55:old\nDOMAIN=test.example.org\n"
        token = "55:" + "X" * 32
        self.assertEqual(
            replace_token(config, token, lambda _: 55), config.replace("55:old", token)
        )
        with self.assertRaises(ValueError):
            replace_token(config, token, lambda _: 56)

    def test_reject_other_bot_locally(self):
        verify = Mock()
        with self.assertRaises(ValueError):
            replace_token("BOT_TOKEN=55:old\n", "56:" + "X" * 32, verify)
        verify.assert_not_called()
