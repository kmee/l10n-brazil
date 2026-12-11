# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from contextlib import contextmanager
from datetime import date, datetime
from unittest import mock

import pytz

from odoo import Command, fields
from odoo.exceptions import UserError
from odoo.tests import Form, TransactionCase, tagged

from odoo.addons.l10n_br_fiscal.tests.tools import load_fiscal_fixture_files

# Local clock (UTC, naive, as Odoo stores): 12:00 BRT
T_DRAFT = datetime(2026, 12, 30, 15, 0, 0)
T_2026 = datetime(2026, 12, 31, 15, 0, 0)
T_2027 = datetime(2027, 1, 1, 15, 0, 0)
T_BRT_2330 = datetime(2027, 1, 1, 2, 30, 0)  # 31/12/2026 23:30 BRT


@contextmanager
def clock(utc_dt):
    """Simulated now(), today() and context_today() of Odoo."""

    def _context_today(record, timestamp=None):
        ts = timestamp or utc_dt
        tz_name = record._context.get("tz") or record.env.user.tz
        if tz_name:
            return pytz.utc.localize(ts).astimezone(pytz.timezone(tz_name)).date()
        return ts.date()

    with (
        mock.patch.object(fields.Datetime, "now", staticmethod(lambda *a: utc_dt)),
        mock.patch.object(fields.Date, "today", staticmethod(lambda *a: utc_dt.date())),
        mock.patch.object(fields.Date, "context_today", staticmethod(_context_today)),
    ):
        yield


@tagged("post_install", "-at_install")
class TestRemapOnPost(TransactionCase):
    """A draft mapped in 2026 keeps the 2026 rules when it is posted in 2027
    unless the fiscal lines are mapped again on the date of the emission."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        load_fiscal_fixture_files(cls.env)
        cls.company = cls.env.ref("l10n_br_base.empresa_lucro_presumido")
        cls.env.user.company_ids |= cls.company
        cls.env.user.company_id = cls.company
        cls.env.user.tz = "America/Sao_Paulo"
        cls.env.user.groups_id += cls.env.ref("l10n_br_fiscal.group_user")
        nfe_group = cls.env.ref("l10n_br_nfe.group_user", raise_if_not_found=False)
        if nfe_group:
            cls.env.user.groups_id += nfe_group
        cls.partner = cls.env.ref("l10n_br_base.res_partner_cliente1_sp")
        cls.operation = cls.env.ref("l10n_br_fiscal.fo_venda")
        cls.product = cls.env.ref("product.product_product_6")
        # The IBS of 2027 shares the tax between the state and the city
        ibs_group = cls.env.ref("l10n_br_fiscal.tax_group_ibs")
        cls.tax_2026 = cls.env.ref("l10n_br_fiscal.tax_ibs_0_1")
        cls.tax_2027 = cls.env["l10n_br_fiscal.tax"].create(
            {
                "name": "IBS 0,05% UF + 0,05% Mun (test)",
                "tax_group_id": ibs_group.id,
                "percent_amount": 0.10,
                "percent_reduction": 0.0,
                "percent_debit_credit": 0.0,
                "value_amount": 0.0,
                "icmsst_mva_percent": 0.0,
                "icmsst_value": 0.0,
                "ibs_mun_percent": 0.05,
                "cst_in_id": cls.env.ref("l10n_br_fiscal.cst_ibs_000").id,
                "cst_out_id": cls.env.ref("l10n_br_fiscal.cst_ibs_000").id,
            }
        )
        for operation_line in cls.operation.line_ids:
            cls._create_definition(
                operation_line, ibs_group, cls.tax_2026, date_end="2026-12-31 23:59:59"
            )
            cls._create_definition(
                operation_line,
                ibs_group,
                cls.tax_2027,
                date_start="2027-01-01 00:00:00",
            )

    @classmethod
    def _create_definition(cls, operation_line, group, tax, **dates):
        return cls.env["l10n_br_fiscal.tax.definition"].create(
            {
                "code": f"IBS{tax.id}"[:8],
                "name": tax.name,
                "tax_group_id": group.id,
                "tax_id": tax.id,
                "fiscal_operation_line_id": operation_line.id,
                "state": "approved",
                **dates,
            }
        )

    def _draft_invoice(self, when=T_DRAFT, price=200000.0):
        """Customer invoice created in the screen on the day `when`."""
        with clock(when):
            form = Form(
                self.env["account.move"].with_context(default_move_type="out_invoice")
            )
            form.partner_id = self.partner
            form.document_type_id = self.env.ref("l10n_br_fiscal.document_55")
            form.document_serie_id = self.env.ref(
                "l10n_br_fiscal.empresa_lc_document_55_serie_1"
            )
            form.fiscal_operation_id = self.operation
            with form.invoice_line_ids.new() as line_form:
                line_form.product_id = self.product
                line_form.quantity = 1.0
                line_form.price_unit = price
            move = form.save()
        self._set_creation_date(move, when)
        return move

    def _set_creation_date(self, move, when):
        """create_date comes from the transaction, not from the mocked clock."""
        self.env.flush_all()
        for table, ids in (
            ("account_move", move.ids),
            ("account_move_line", move.line_ids.ids),
            ("l10n_br_fiscal_document", move.fiscal_document_id.ids),
            (
                "l10n_br_fiscal_document_line",
                move.invoice_line_ids.fiscal_document_line_id.ids,
            ),
        ):
            self.env.cr.execute(
                f"UPDATE {table} SET create_date = %s WHERE id IN %s",  # noqa: S608
                (when, tuple(ids) or (0,)),
            )
        self.env.invalidate_all()

    def _fiscal_line(self, move):
        return move.invoice_line_ids.filtered(
            lambda line: line.display_type == "product"
        ).fiscal_document_line_id

    def _assert_rules_of_2026(self, line):
        self.assertEqual(line.ibs_tax_id, self.tax_2026)
        self.assertTrue(line.ibs_value)
        self.assertEqual(line.ibs_mun_percent, 0.0)
        self.assertEqual(line.ibs_mun_value, 0.0)

    def _assert_rules_of_2027(self, line):
        self.assertEqual(line.ibs_tax_id, self.tax_2027)
        self.assertEqual(line.ibs_percent, 0.10)
        self.assertEqual(line.ibs_mun_percent, 0.05)
        self.assertTrue(line.ibs_value)
        # the oracle: the municipal half of the IBS, the state one is the rest
        self.assertEqual(
            line.ibs_mun_value, self.company.currency_id.round(line.ibs_value / 2)
        )

    # DEF-04 ----------------------------------------------------------------

    def test_draft_of_2026_posted_in_2027_gets_the_rules_of_2027(self):
        move = self._draft_invoice()
        line = self._fiscal_line(move)
        self._assert_rules_of_2026(line)
        self.assertFalse(move.fiscal_document_id.document_date)
        with clock(T_2027):
            move.action_post()
        self.assertEqual(move.state, "posted")
        self._assert_rules_of_2027(line)
        self.assertEqual(move.fiscal_document_id.document_date, T_2027)
        self.assertIn("taxes were computed again", move.message_ids[0].body)

    def test_draft_of_2026_posted_in_2026_keeps_the_rules_of_2026(self):
        move = self._draft_invoice()
        line = self._fiscal_line(move)
        ibs_value = line.ibs_value
        with clock(T_2026):
            move.action_post()
        self.assertEqual(move.state, "posted")
        self._assert_rules_of_2026(line)
        self.assertEqual(line.ibs_value, ibs_value)

    def test_draft_posted_on_the_day_it_was_mapped_is_not_mapped_again(self):
        move = self._draft_invoice(when=T_2027)
        with (
            clock(T_2027),
            mock.patch.object(
                type(move), "_remap_fiscal_lines", autospec=True
            ) as remap,
        ):
            move.action_post()
        remap.assert_not_called()

    def test_a_line_added_on_the_day_of_the_post_does_not_hide_the_old_one(self):
        """The mapping date is the oldest one of the lines, not the newest."""
        move = self._draft_invoice()
        with clock(T_2027):
            move.write(
                {
                    "invoice_line_ids": [
                        Command.create(
                            {
                                "product_id": self.product.id,
                                "quantity": 1.0,
                                "price_unit": 1000.0,
                                "fiscal_operation_id": self.operation.id,
                            }
                        )
                    ]
                }
            )
        new_line = move.invoice_line_ids.sorted("id")[-1].fiscal_document_line_id
        self.assertTrue(new_line)
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE l10n_br_fiscal_document_line SET create_date = %s WHERE id = %s",
            (T_2027, new_line.id),
        )
        self.env.invalidate_all()
        old_line = move.invoice_line_ids.sorted("id")[0].fiscal_document_line_id
        self._assert_rules_of_2026(old_line)
        self.assertEqual(move._fiscal_mapping_date(), T_DRAFT)
        with clock(T_2027):
            move.action_post()
        self._assert_rules_of_2027(old_line)

    def test_manual_cfop_is_kept_when_no_rule_changes_between_the_days(self):
        """Posting on another day inside 2026 is not a change of rules."""
        move = self._draft_invoice()
        line = self._fiscal_line(move)
        other_cfop = self.env["l10n_br_fiscal.cfop"].search(
            [("id", "!=", line.cfop_id.id)], limit=1
        )
        line.cfop_id = other_cfop
        with clock(T_2026):
            move.action_post()
        self.assertEqual(move.state, "posted")
        self.assertEqual(line.cfop_id, other_cfop)
        self.assertFalse(
            move.message_ids.filtered(
                lambda msg: "taxes were computed again" in (msg.body or "")
            )
        )

    def test_draft_of_november_posted_in_december_is_not_mapped_again(self):
        move = self._draft_invoice(when=datetime(2026, 11, 10, 15, 0, 0))
        with (
            clock(datetime(2026, 12, 12, 15, 0, 0)),
            mock.patch.object(
                type(move), "_remap_fiscal_lines", autospec=True
            ) as remap,
        ):
            self.assertFalse(move._remap_fiscal_lines_on_post())
        remap.assert_not_called()

    def test_a_definition_that_ends_in_the_interval_maps_the_draft_again(self):
        """The boundary is a tax definition, not only the end of PIS/COFINS."""
        self.env["l10n_br_fiscal.tax.definition"].search(
            [("tax_id", "=", self.tax_2026.id)]
        ).write({"date_end": "2026-12-15"})
        move = self._draft_invoice(when=datetime(2026, 12, 10, 15, 0, 0))
        with clock(datetime(2026, 12, 20, 15, 0, 0)):
            self.assertTrue(move._remap_fiscal_lines_on_post())

    def test_post_with_a_fiscal_date_does_not_map_again(self):
        """A date set on the document was already used by the mapping."""
        move = self._draft_invoice()
        with clock(T_2027):
            move.fiscal_document_id.document_date = T_2027
        with (
            clock(T_2027),
            mock.patch.object(
                type(move), "_remap_fiscal_lines", autospec=True
            ) as remap,
        ):
            move.action_post()
        remap.assert_not_called()

    def test_vendor_bill_is_not_mapped_again_on_post(self):
        """The reference of a vendor bill is the document of the supplier."""
        move = self._draft_invoice()
        move.fiscal_document_id.issuer = "partner"
        with (
            clock(T_2027),
            mock.patch.object(
                type(move), "_remap_fiscal_lines", autospec=True
            ) as remap,
        ):
            self.assertFalse(
                move._remap_fiscal_lines_on_post(),
            )
        remap.assert_not_called()

    def test_the_invoice_date_typed_by_the_user_is_kept_on_post(self):
        move = self._draft_invoice()
        move.invoice_date = date(2026, 12, 30)
        with clock(T_2027):
            move.action_post()
        self.assertEqual(move.invoice_date, date(2026, 12, 30))

    # DEF-09 ----------------------------------------------------------------

    def _unposted_invoice(self, invoice_date=False, document_date=False):
        pis_cofins = self.env.ref("l10n_br_fiscal.tax_pis_outros") | self.env.ref(
            "l10n_br_fiscal.tax_cofins_outros"
        )
        return self.env["account.move"].new(
            {
                "move_type": "out_invoice",
                "invoice_date": invoice_date,
                "invoice_line_ids": [
                    Command.create({"fiscal_tax_ids": [Command.set(pis_cofins.ids)]})
                ],
            }
        )

    def test_sunset_block_without_invoice_date_uses_today(self):
        self.company.pis_cofins_sunset_block = True
        invoice = self._unposted_invoice()
        with clock(T_2027), self.assertRaises(UserError):
            invoice._check_pis_cofins_sunset_block()
        with clock(T_2026):
            invoice._check_pis_cofins_sunset_block()

    def test_sunset_block_at_23_30_brt_uses_the_company_day(self):
        """31/12/2026 23:30 BRT is already 01/01/2027 in UTC."""
        self.company.pis_cofins_sunset_block = True
        invoice = self._unposted_invoice()
        with clock(T_BRT_2330):
            invoice._check_pis_cofins_sunset_block()

    def test_sunset_block_prefers_the_invoice_date(self):
        self.company.pis_cofins_sunset_block = True
        invoice = self._unposted_invoice(invoice_date=date(2026, 12, 31))
        with clock(T_2027):
            invoice._check_pis_cofins_sunset_block()

    def test_post_maps_again_before_the_sunset_block(self):
        """A draft of December posted in 2027 is mapped again, not blocked."""
        self.company.pis_cofins_sunset_block = True
        move = self._draft_invoice()
        calls = []
        with (
            clock(T_2027),
            mock.patch.object(
                type(move),
                "_remap_fiscal_lines_on_post",
                autospec=True,
                side_effect=lambda *a, **k: calls.append("remap"),
            ),
            mock.patch.object(
                type(move),
                "_check_pis_cofins_sunset_block",
                autospec=True,
                side_effect=lambda *a, **k: calls.append("block"),
            ),
        ):
            move.action_post()
        self.assertEqual(calls, ["remap", "block"])

    # DEF-12 ----------------------------------------------------------------

    def _skip_without_document_key(self):
        if "nfe40_cNF" not in self.env["l10n_br_fiscal.document"]._fields:
            self.skipTest("l10n_br_nfe is not installed")

    def test_repost_after_redating_to_the_next_year(self):
        self._skip_without_document_key()
        move = self._draft_invoice()
        with clock(T_2026):
            move.action_post()
        document = move.fiscal_document_id
        self.assertEqual(document.document_key[2:6], "2612")
        with clock(T_2026):
            move.button_draft()
        self.assertEqual(move.state, "draft")
        wizard = self.env["l10n_br_account.fiscal.remap.wizard"].with_context(
            active_ids=move.ids
        )
        with clock(T_2027):
            wizard.create({"document_date": T_2027}).action_remap()
            self.assertFalse(document.document_key)
            move.action_post()
        self.assertEqual(move.state, "posted")
        self.assertEqual(document.document_key[2:6], "2701")
        self._assert_rules_of_2027(self._fiscal_line(move))

    def test_remap_never_touches_an_authorized_document(self):
        move = self._draft_invoice()
        with clock(T_2026):
            move.action_post()
        with self.assertRaises(UserError):
            move._remap_fiscal_lines(T_2027)

    # DEF-05 ----------------------------------------------------------------

    def _skip_without_edi(self):
        if not hasattr(
            self.env["l10n_br_fiscal.document"], "_refresh_document_date_before_send"
        ):
            self.skipTest("l10n_br_fiscal_edi is not installed")
        self._skip_without_document_key()

    def test_future_date_replaced_by_now_before_send_maps_the_lines_again(self):
        self._skip_without_edi()
        move = self._draft_invoice()
        document = move.fiscal_document_id
        with clock(T_2026):
            # typed by the user: the emission is scheduled for 03/01/2027
            document.document_date = datetime(2027, 1, 3, 15, 0, 0)
            document._onchange_document_date()
        line = self._fiscal_line(move)
        self._assert_rules_of_2027(line)
        with clock(T_2026):
            move.action_post()
            self.assertEqual(document.document_key[2:6], "2701")
            document._refresh_document_date_before_send()
        self.assertEqual(document.document_date, T_2026)
        self.assertEqual(document.document_key[2:6], "2612")
        self._assert_rules_of_2026(line)

    def test_resend_after_midnight_maps_the_lines_again(self):
        """Rejection 703 on 31/12: the resend after midnight carries the date
        of 2027 and so the rules of 2027."""
        self._skip_without_edi()
        move = self._draft_invoice()
        document = move.fiscal_document_id
        with clock(T_2026):
            move.action_post()
        line = self._fiscal_line(move)
        self._assert_rules_of_2026(line)
        document.write({"state_edoc": "rejeitada", "status_code": "703"})
        with clock(T_2027):
            document._refresh_document_date_before_send()
        self.assertEqual(document.document_date, T_2027)
        self.assertEqual(document.document_key[2:6], "2701")
        self._assert_rules_of_2027(line)

    def test_resend_keeps_the_rules_when_the_date_is_kept(self):
        self._skip_without_edi()
        move = self._draft_invoice()
        document = move.fiscal_document_id
        with clock(T_2026):
            move.action_post()
        document.write({"state_edoc": "rejeitada", "status_code": "539"})
        with (
            clock(T_2027),
            mock.patch.object(
                type(document), "_onchange_document_date", autospec=True
            ) as onchange,
        ):
            document._refresh_document_date_before_send()
        onchange.assert_not_called()
        self.assertEqual(document.document_date, T_2026)
        self._assert_rules_of_2026(self._fiscal_line(move))
