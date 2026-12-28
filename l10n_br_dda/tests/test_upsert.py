# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import os
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tools import mute_logger

from .common import PAYER, PAYER_2, DdaCommon, make_cnpj

DEBIT_LOGGER = "odoo.addons.l10n_br_dda.models.dda_debit"


class TestUpsert(DdaCommon):
    def test_upsert_is_idempotent_and_dedups_sources(self):
        vals = self.boleto(make_cnpj("814323900001"), 150.0, self.day(5))
        first = self.upsert(vals, source_key="connection:1")
        second = self.upsert(vals, source_key="connection:1")
        self.assertEqual(first, second)
        self.assertEqual(len(first), 1)
        # The same boleto seen in another connection and in a CNAB file.
        self.upsert(vals, source_key="connection:2")
        self.upsert(vals, source_type="cnab", source_key="cnab:abc")
        self.assertEqual(len(first.source_ids), 3)
        self.assertEqual(
            sorted(first.source_ids.mapped("source_key")),
            ["cnab:abc", "connection:1", "connection:2"],
        )
        count = self.env["l10n_br_dda.debit"].search_count(
            [("digitable_line", "=", vals["digitable_line"])]
        )
        self.assertEqual(count, 1)

    def test_digitable_line_is_normalized(self):
        vals = self.boleto(make_cnpj("717103450001"), 99.0, self.day(5))
        formatted = vals["digitable_line"]
        vals["digitable_line"] = f"{formatted[:5]}.{formatted[5:]}"
        debit = self.upsert(vals)
        self.assertEqual(debit.digitable_line, formatted)

    def test_never_overwrites_known_due_date_with_empty(self):
        vals = self.boleto(make_cnpj("754413400001"), 80.0, self.day(7))
        debit = self.upsert(vals)
        again = dict(vals, date_due="0001-01-01")
        self.upsert(again)
        self.assertEqual(debit.date_due, self.day(7))
        self.upsert(dict(vals, date_due=None, amount=81.0))
        self.assertEqual(debit.date_due, self.day(7))
        self.assertEqual(debit.amount, 81.0)

    def test_routes_company_by_payer_cnpj(self):
        vendor = make_cnpj("841914670001")
        one = self.upsert(self.boleto(vendor, 10.0, self.day(3)))
        two = self.upsert(self.boleto(vendor, 10.0, self.day(3), payer_cnpj=PAYER_2))
        self.assertEqual(one.company_id, self.company)
        self.assertEqual(two.company_id, self.company_2)
        with mute_logger(DEBIT_LOGGER):
            unknown = self.upsert(
                self.boleto(
                    vendor, 10.0, self.day(3), payer_cnpj=make_cnpj("829863969999")
                )
            )
        self.assertFalse(unknown)

    def test_cnpj_display_fields_are_masked(self):
        debit = self.Debit.create(
            {
                "payer_cnpj": PAYER,
                "digitable_line": "3888" + "9" * 43,
                "beneficiary_vat": "12ABC34501DE35",
                "guarantor_vat": "94623756000130",
                "amount": 10.0,
            }
        )
        self.assertEqual(debit.payer_cnpj_display, "82.688.625/0001-52")
        self.assertEqual(debit.beneficiary_vat_display, "12.ABC.345/01DE-35")
        self.assertEqual(debit.guarantor_vat_display, "94.623.756/0001-30")
        # The raw fields stay digits only, for search and filters.
        self.assertEqual(debit.beneficiary_vat, "12ABC34501DE35")
        # A CPF or an empty value is not forced into the CNPJ shape.
        debit.guarantor_vat = False
        debit.beneficiary_vat = "12345678901"
        self.assertFalse(debit.guarantor_vat_display)
        self.assertEqual(debit.beneficiary_vat_display, "12345678901")

    def test_alphanumeric_payer_is_text(self):
        vals = self.boleto(
            "12ABC34501DE35", 10.0, self.day(3), payer_cnpj="99ABC34501DE35"
        )
        with mute_logger(DEBIT_LOGGER):
            self.assertFalse(self.upsert(vals))
        normalized = self.Debit._dda_normalize_vals(
            {"beneficiary_vat": "12.abc.345/01de-35"}
        )
        self.assertEqual(normalized["beneficiary_vat"], "12ABC34501DE35")

    def test_paid_from_source_is_paid_elsewhere_without_posting(self):
        vendor = self.make_vendor("Pago Fora", "753842030001")
        bill = self.make_bill(vendor, 300.0, self.day(4))
        vals = self.boleto(self.cnpj_of(vendor), 300.0, self.day(4))
        debit = self.upsert(vals)
        moves_before = self.env["account.move"].search_count([])
        self.upsert(dict(vals, status="PAGO"))
        self.assertEqual(debit.state, "paid_elsewhere")
        self.assertEqual(self.env["account.move"].search_count([]), moves_before)
        self.assertEqual(bill.payment_state, "not_paid")

    def test_cancelled_warns_linked_bill(self):
        vendor = self.make_vendor("Cancelado", "832534770001")
        bill = self.make_bill(vendor, 310.0, self.day(4))
        vals = self.boleto(self.cnpj_of(vendor), 310.0, self.day(4))
        debit = self.upsert(vals)
        debit.action_link(self.payable_line(bill).ids)
        self.assertEqual(debit.state, "linked")
        before = len(bill.message_ids)
        self.upsert(dict(vals, status="CANCELADO"))
        self.assertEqual(debit.state, "cancelled")
        self.assertGreater(len(bill.message_ids), before)
        # The line is free again for another boleto.
        other = self.upsert(self.boleto(self.cnpj_of(vendor), 310.0, self.day(4)))
        self.assertEqual(other.match_ids.move_line_ids, self.payable_line(bill))

    def test_out_of_order_update_is_ignored(self):
        vals = self.boleto(make_cnpj("742305220001"), 55.0, self.day(9))
        newer = datetime(2026, 10, 20, 12, 0, 0)
        older = datetime(2026, 10, 19, 12, 0, 0)
        debit = self.upsert(dict(vals, updated_at=newer))
        self.upsert(dict(vals, amount=999.0, updated_at=older))
        self.assertEqual(debit.amount, 55.0)

    def test_an_aware_update_time_is_stored_in_utc_whatever_the_server_zone(self):
        vals = self.boleto(make_cnpj("742305220002"), 56.0, self.day(9))
        moment = datetime(2026, 10, 20, 9, 0, tzinfo=timezone(timedelta(hours=-3)))
        self.addCleanup(time.tzset)
        with patch.dict(os.environ, {"TZ": "JST-9"}):
            time.tzset()
            debit = self.upsert(dict(vals, updated_at=moment))
        self.assertEqual(debit.bank_updated_at, datetime(2026, 10, 20, 12, 0))

    def test_refused_is_ignored_and_open_again_reopens_cancelled(self):
        vals = self.boleto(make_cnpj("896874190001"), 70.0, self.day(9))
        debit = self.upsert(dict(vals, status="RECUSADO"))
        self.assertEqual(debit.state, "ignored")
        other = self.boleto(make_cnpj("896874190001"), 71.0, self.day(9))
        debit2 = self.upsert(dict(other, status="CANCELADO"))
        self.assertEqual(debit2.state, "cancelled")
        self.upsert(other)
        self.assertIn(debit2.state, ("new", "suggested", "suspect"))
        self.assertTrue(PAYER)

    # === boletos the bank stopped listing === #

    def _linked(self):
        vendor = self.make_vendor("Vendor Unlisted", "457301220001")
        bill = self.make_bill(vendor, 640.0, self.day(5), "77")
        vals = self.boleto(self.cnpj_of(vendor), 640.0, self.day(5))
        debit = self.upsert(vals)
        debit.action_link(self.payable_line(bill).ids)
        return bill, debit, vals

    def test_unlisted_keeps_the_state_and_the_link(self):
        bill, debit, _vals = self._linked()
        now = fields.Datetime.now()
        self.assertEqual(debit._dda_mark_unlisted(now), debit)
        self.assertEqual(debit.unlisted_since, now)
        self.assertEqual(debit.state, "linked")
        self.assertIn("Not open at the bank", debit.alert_labels)
        self.assertTrue(debit.allocation_ids)
        for record in (bill, debit):
            self.assertIn("no longer lists", record.message_ids[0].body)
        # Already flagged: the first date stays and the note is not repeated.
        messages = bill.message_ids
        later = now + timedelta(days=1)
        self.assertFalse(debit._dda_mark_unlisted(later))
        self.assertEqual(debit.unlisted_since, now)
        self.assertEqual(bill.message_ids, messages)

    def test_seen_again_clears_unlisted(self):
        _bill, debit, vals = self._linked()
        debit._dda_mark_unlisted(fields.Datetime.now())
        self.upsert(vals)
        self.assertFalse(debit.unlisted_since)
        self.assertNotIn("Not open", debit.alert_labels or "")
        self.assertEqual(debit.state, "linked")

    def test_unlisted_is_written_only_by_the_module(self):
        _bill, debit, _vals = self._linked()
        with self.assertRaises(AccessError):
            debit.with_user(self.make_dda_user()).write(
                {"unlisted_since": fields.Datetime.now()}
            )
