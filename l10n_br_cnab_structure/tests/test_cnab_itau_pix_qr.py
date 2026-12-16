# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase

# EMV payload of a dynamic PIX QR Code (merchant account 26: GUI
# br.gov.bcb.pix and the URL of the payload, 25)
PIX_URL = "qr.example.com/v2/cobv/9d36b84fc70b478fb95c12729b90ca25"
PIX_PAYLOAD = (
    "000201010212"
    + "26"
    + f"{4 + 14 + 4 + len(PIX_URL):02d}"
    + "0014br.gov.bcb.pix"
    + f"25{len(PIX_URL):02d}{PIX_URL}"
    + "52040000530398654041.005802BR5913FULANO DE TAL6008BRASILIA62070503***6304ABCD"
)


@tagged("post_install", "-at_install")
class TestCnabItauPixQr(TransactionCase):
    """The way 47 (PIX QR Code) of the Itau 240 payments is shipped in the
    data, so an update of the module does not revert it."""

    def _field(self, suffix):
        return self.env.ref(
            f"l10n_br_cnab_structure.cnab_itau_240_boleto_segmento_{suffix}"
        )

    def _send(self, suffix, content, **kwargs):
        field = self._field(suffix)
        value = field.eval_compute_value(
            content, field.sending_dynamic_content, **kwargs
        )
        return field.format(field.size, field.type, value)

    def test_way_47_goes_through_segment_j(self):
        way_47 = self.env.ref("l10n_br_cnab_structure.cnab_itau_240_pay_way_47")
        self.assertIn(way_47, self._field("j").cnab_payment_way_ids)
        self.assertIn(way_47, self._field("j52pix").cnab_payment_way_ids)

    def test_segment_j_barcode_is_blank_for_a_pix_payload(self):
        for suffix in ("j_18_20", "j_21_21", "j_22_22", "j_23_26", "j_37_61"):
            field = self._field(suffix)
            self.assertEqual(self._send(suffix, PIX_PAYLOAD), "0" * field.size)
        # a boleto barcode keeps its slices
        barcode = "34191790010104351004791020150008291070026000"
        self.assertEqual(self._send("j_18_20", barcode), "341")

    def test_segment_j52pix_sends_the_url_verbatim(self):
        self.assertEqual(self._field("j52pix_132_208").type, "raw")
        self.assertEqual(
            self._send("j52pix_132_208", PIX_PAYLOAD), PIX_URL.ljust(77)
        )
        self.assertEqual(self._send("j52pix_4_7", "", seq_batch=3), "0003")
        self.assertEqual(
            self._send("j52pix_9_13", "", seq_record_detail=12), "00012"
        )
        self.assertEqual(self._field("j52pix_15_17").default_value, "000")
        self.assertEqual(self._field("j52pix_20_20").default_value, "2")
        self.assertEqual(self._send("j52pix_76_76", True), "2")
        self.assertEqual(self._send("j52pix_76_76", False), "1")

    def test_segment_j52pix_finds_the_gui_in_any_case(self):
        """EMV payloads of some PSPs carry the GUI in upper case."""
        for gui in ("BR.GOV.BCB.PIX", "Br.Gov.Bcb.Pix"):
            payload = PIX_PAYLOAD.replace("br.gov.bcb.pix", gui)
            self.assertIn(gui, payload)
            self.assertEqual(
                self._send("j52pix_132_208", payload), PIX_URL.ljust(77)
            )

    def test_segment_j52pix_without_gui_sends_blank(self):
        self.assertEqual(self._send("j52pix_132_208", "000201"), " " * 77)

    def test_segment_j52pix_url_longer_than_the_field_is_an_error(self):
        url = "qr.example.com/v2/cobv/" + "a" * 60
        self.assertGreater(len(url), 77)
        payload = (
            "000201010212"
            + f"26{4 + 14 + 4 + len(url):02d}0014br.gov.bcb.pix"
            + f"25{len(url):02d}{url}"
            + "5204000053039865802BR6304ABCD"
        )
        with self.assertRaises(UserError):
            self._send("j52pix_132_208", payload)
