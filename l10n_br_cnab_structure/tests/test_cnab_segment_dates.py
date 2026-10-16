# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from datetime import date

from odoo.tests import tagged
from odoo.tests.common import TransactionCase

from odoo.addons.account.tests.common import AccountTestInvoicingCommon

BOLETO_DIGITABLE_LINE = "00190123435678901234356789012343399010000123456"


class FakePaymentLine:
    """Minimal stand-in for an account.payment.line read by the CNAB fields."""

    def __init__(self, due_date, pay_date):
        self.ml_maturity_date = due_date
        self.date = pay_date


@tagged("post_install", "-at_install")
class TestCnabSegmentDates(TransactionCase):
    def _output(self, xml_id, line):
        field = self.env.ref(f"l10n_br_cnab_structure.{xml_id}")
        return field.output(line)[1]

    def test_itau_segment_j_dates_and_currency_quantity(self):
        """Itau segment J: due and payment dates of the line, currency quantity
        (168-182) filled with zeros."""
        line = FakePaymentLine(date(2026, 10, 30), date(2026, 10, 28))
        self.assertEqual(
            self._output("cnab_itau_240_boleto_segmento_j_92_99", line), "30102026"
        )
        self.assertEqual(
            self._output("cnab_itau_240_boleto_segmento_j_145_152", line), "28102026"
        )
        self.assertEqual(
            self._output("cnab_itau_240_boleto_segmento_j_168_182", None), "0" * 15
        )

    def test_itau_segment_j_discount_keeps_cents(self):
        """Itau segment J discount (115-129) is sent with two decimals."""

        class Line:
            discount_value = 10.5

        self.assertEqual(
            self._output("cnab_itau_240_boleto_segmento_j_115_129", Line()),
            "1050".zfill(15),
        )


@tagged("post_install", "-at_install")
class TestCnabBoletoBatchTotal(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        cls.chart_template = "br_oca_generic"
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.company = cls.company_data["company"]
        cls.company.update({"vat": "82688625000152"})
        cls.env.user.company_id = cls.company.id
        cls.partner_a.update({"vat": "45823449000198"})

    def _create_boleto_order(self, bank_xid, prefix, code, **line_vals):
        bank = self.env.ref(bank_xid)
        account = self.env["res.partner.bank"].create(
            {
                "acc_number": "99887",
                "bra_number": "4321",
                "bank_id": bank.id,
                "company_id": self.company.id,
                "partner_id": self.company.partner_id.id,
            }
        )
        journal = self.env["account.journal"].create(
            {
                "name": f"Bank {code}",
                "type": "bank",
                "code": code,
                "bank_account_id": account.id,
                "bank_id": bank.id,
            }
        )
        mode = self.env["account.payment.mode"].create(
            {
                "name": f"Mode {code}",
                "bank_account_link": "fixed",
                "company_id": self.company.id,
                "payment_method_id": self.env.ref(
                    "l10n_br_account_payment_order.payment_mode_type_cnab240_out"
                ).id,
                "payment_mode_domain": "boleto",
                "payment_order_ok": True,
                "fixed_journal_id": journal.id,
                "cnab_structure_id": self.env.ref(
                    f"l10n_br_cnab_structure.{prefix}"
                ).id,
                "cnab_payment_way_ids": [
                    (
                        6,
                        0,
                        [
                            self.env.ref(
                                f"l10n_br_cnab_structure.{prefix}_pay_way_31"
                            ).id
                        ],
                    )
                ],
                "cnab_processor": "oca_processor",
            }
        )
        order = self.env["account.payment.order"].create(
            {
                "payment_mode_id": mode.id,
                "state": "draft",
                "company_id": self.company.id,
                "journal_id": journal.id,
            }
        )
        vals = {
            "order_id": order.id,
            "partner_id": self.partner_a.id,
            "amount_currency": 1234.0,
            "communication": "BOLETO TEST",
            "barcode": BOLETO_DIGITABLE_LINE,
        }
        vals.update(line_vals)
        self.env["account.payment.line"].create(vals)
        return order

    def _assert_boleto_batch_total(self, bank_xid, prefix, code):
        order = self._create_boleto_order(bank_xid, prefix, code, amount_currency=100.0)
        self.env["account.payment.line"].create(
            {
                "order_id": order.id,
                "partner_id": self.partner_a.id,
                "amount_currency": 50.25,
                "communication": "BOLETO TEST 2",
                "barcode": BOLETO_DIGITABLE_LINE,
            }
        )
        batch = order.cnab_structure_id.output_dicts(order).batches[0]
        self.assertEqual(batch.trailer.output()[23:41], "15025".zfill(18))

    def test_itau_boleto_batch_total(self):
        self._assert_boleto_batch_total(
            "l10n_br_base.res_bank_341", "cnab_itau_240", "BNKI"
        )

    def test_bb_boleto_batch_total(self):
        self._assert_boleto_batch_total(
            "l10n_br_base.res_bank_001", "cnab_bb_240", "BNKB"
        )

    def test_santander_boleto_batch_total(self):
        self._assert_boleto_batch_total(
            "l10n_br_base.res_bank_033", "cnab_santander_240", "BNKT"
        )

    def test_sicoob_boleto_batch_total(self):
        self._assert_boleto_batch_total(
            "l10n_br_base.res_bank_756", "cnab_sicoob_240", "BNKS"
        )
