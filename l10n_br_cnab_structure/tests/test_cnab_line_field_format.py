# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged("post_install", "-at_install")
class TestCnabLineFieldFormat(TransactionCase):
    def setUp(self):
        super().setUp()
        self.field = self.env["l10n_br_cnab.line.field"].new(
            {"assumed_comma": 0, "start_pos": 1, "end_pos": 40}
        )

    def test_raw_keeps_the_content_verbatim(self):
        """A PIX QR Code URL keeps its case, dots and slashes."""
        url = "qr.iugu.com/public/payload/v2/AbC-123+x@y"
        value = self.field.format(60, "raw", f" {url} ")
        self.assertEqual(value, url.ljust(60))

    def test_raw_removes_accents_and_truncates(self):
        self.assertEqual(self.field.format(5, "raw", "Ação/xyz"), "Acao/")

    def test_alpha_is_still_upper_and_without_symbols(self):
        self.assertEqual(
            self.field.format(12, "alpha", "qr.iugu/Ab"), "QRIUGUAB".ljust(12)
        )
