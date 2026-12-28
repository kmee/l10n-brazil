# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
"""Banks whose DDA is an adapter of its own (`brbank.adapters_dda`)."""

from datetime import timedelta
from unittest.mock import patch

from brbank import registro
from brbank.erros import AdapterNaoEncontrado, Validacao

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.l10n_br_bank_connection.tests.fake_bank import FakeAdapter
from odoo.addons.l10n_br_dda.tests.common import PAYER, PAYER_2

from ..utils import source_key
from .common import CONNECTION_LOGGER, CRON_TRIGGER, DdaBrbankCommon, make_debit
from .fake_dda import FAKE_LISTED, STATE, FakeDdaAdapter, FakeListedDdaAdapter


def _dda_class(name):
    if name == FAKE_LISTED:
        return FakeListedDdaAdapter
    raise AdapterNaoEncontrado(name)


class ListedCommon(DdaBrbankCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        registro.registrar_adapter(FAKE_LISTED, FakeAdapter)
        cls.addClassCleanup(lambda: registro._manuais.pop(FAKE_LISTED, None))
        cls.startClassPatcher(
            patch.object(registro, "obter_classe_dda", side_effect=_dda_class)
        )
        cls.account = cls._bank_account(cls.company, "38000", "1")

    @classmethod
    def _bank_account(cls, company, number, digit):
        return cls.env["res.partner.bank"].create(
            {
                "partner_id": company.partner_id.id,
                "company_id": company.id,
                "bank_id": cls.env["res.bank"].create({"name": "Listed bank"}).id,
                "bra_number": "0100",
                "acc_number": number,
                "acc_number_dig": digit,
            }
        )

    def setUp(self):
        super().setUp()
        self.listed = self.new_connection(
            name="Listed bank",
            adapter=FAKE_LISTED,
            dda_bank_account_id=self.account.id,
        )


@tagged("post_install", "-at_install")
class TestDdaAdapter(ListedCommon):
    def test_the_dda_list_comes_before_the_charge_adapter(self):
        self.assertIs(self.listed._dda_adapter_class(), FakeListedDdaAdapter)
        self.assertTrue(self.listed.dda_own_access)
        self.assertTrue(self.listed.dda_needs_account)
        self.assertTrue(self.listed.dda_available)
        self.assertIn("DDA", self.listed.capability_labels)

    def test_a_bank_out_of_the_list_keeps_the_charge_adapter(self):
        self.assertIs(self.connection._dda_adapter_class(), FakeDdaAdapter)
        self.assertFalse(self.connection.dda_own_access)
        self.assertFalse(self.connection.dda_needs_account)
        self.assertTrue(self.connection.dda_available)

    def test_a_bank_without_dda(self):
        self.connection.adapter = "conn_test_fake"
        self.assertIsNone(self.connection._dda_adapter_class())
        self.assertFalse(self.connection.dda_available)

    def test_the_form_shows_the_credentials_dda_needs(self):
        # The charge adapter of this bank has no certificate; its DDA does.
        self.assertTrue(self.listed.uses_certificate)
        self.assertTrue(self.listed.uses_client_id)
        self.assertFalse(self.connection.uses_certificate)

    def test_enable_queries_the_bank_first(self):
        with patch(CRON_TRIGGER) as trigger:
            self.listed.action_enable_dda()
        self.assertTrue(self.listed.dda_enabled)
        self.assertEqual(STATE["calls"], [(PAYER, None, None)])
        self.assertEqual(STATE["activation"], [])
        self.assertTrue(trigger.called)

    def test_enable_refused_by_the_bank(self):
        STATE["error"] = Validacao("banco recusou a requisicao (HTTP 403)")
        with self.assertRaisesRegex(UserError, "HTTP 403"):
            self.listed.action_enable_dda()
        self.assertFalse(self.listed.dda_enabled)
        # The charge side of the connection is not to blame.
        self.assertEqual(self.listed.state, "draft")
        self.assertFalse(self.listed.last_error)

    def test_enable_without_the_account(self):
        self.listed.dda_bank_account_id = False
        with self.assertRaisesRegex(UserError, "DDA account"):
            self.listed.action_enable_dda()
        self.assertFalse(self.listed.dda_enabled)
        self.assertFalse(STATE["calls"])

    def test_enable_without_credentials(self):
        self.listed.client_id = False
        with self.assertRaisesRegex(UserError, "client_id"):
            self.listed.action_enable_dda()

    def test_disable_does_not_call_the_bank(self):
        self.listed.dda_enabled = True
        self.listed.action_disable_dda()
        self.assertFalse(self.listed.dda_enabled)
        self.assertEqual(STATE["activation"], [])
        self.assertFalse(STATE["configs"])

    def test_a_connection_never_connected_joins_the_cron(self):
        self.listed.dda_enabled = True
        self.connection.dda_enabled = True
        self.assertEqual(self.listed.state, "draft")
        # The charge one has to be connected first, as before.
        self.assertEqual(self.connection._dda_connections(), self.listed)

    def test_each_company_uses_its_own_account(self):
        other = self.new_connection(
            name="Other company",
            adapter=FAKE_LISTED,
            company_id=self.company_2.id,
            cnpj=PAYER_2,
            dda_bank_account_id=self._bank_account(self.company_2, "31000", "2").id,
        )
        for connection in (self.listed, other):
            connection.dda_enabled = True
        self.connection._cron_dda_reconcile()
        self.assertEqual(
            {
                (c.agencia, c.conta_corrente, c.digito_conta, c.documento_pagador)
                for c in STATE["configs"]
            },
            {("0100", "38000", "1", PAYER), ("0100", "31000", "2", PAYER_2)},
        )
        self.assertEqual({call[0] for call in STATE["calls"]}, {PAYER, PAYER_2})

    def test_account_with_digit(self):
        self.listed.action_enable_dda()
        self.listed.dda_account_with_digit = True
        self.listed.action_dda_sync_now()
        self.assertEqual(
            [c.conta_com_digito for c in STATE["configs"][:1] + STATE["configs"][-1:]],
            [False, True],
        )

    def test_a_failed_pull_names_the_reason(self):
        self.listed.dda_enabled = True
        STATE["error"] = Validacao("banco recusou a requisicao (HTTP 403)")
        with mute_logger(CONNECTION_LOGGER):
            self.connection._cron_dda_reconcile()
        status = self.listed.dda_sync_status_ids
        self.assertEqual(status.state, "error")
        self.assertIn("HTTP 403", status.message)
        self.assertEqual(self.listed.state, "draft")


@tagged("post_install", "-at_install")
class TestOnlyOpenListing(ListedCommon):
    """A bank that lists only open boletos: what leaves was paid or cancelled."""

    def setUp(self):
        super().setUp()
        self.listed.dda_enabled = True
        STATE["pages"] = [[make_debit(1), make_debit(2), make_debit(3)]]
        self.listed._dda_pull(full=True)
        self.debits = self.debits_of(self.listed).sorted("amount")
        self.assertEqual(len(self.debits), 3)
        self.states = self.debits.mapped("state")
        self.env["l10n_br_dda.debit.source"].search(
            [("source_key", "=", source_key(self.listed))]
        ).last_seen = fields.Datetime.now() - timedelta(days=1)
        STATE["pages"] = [[make_debit(1), make_debit(3)]]

    def flagged(self):
        self.assertEqual(self.debits.mapped("state"), self.states)
        return [bool(debit.unlisted_since) for debit in self.debits]

    def test_a_gone_boleto_is_flagged_not_cancelled(self):
        self.listed._dda_pull(full=True)
        self.assertEqual(self.flagged(), [False, True, False])
        status = self.listed.dda_sync_status_ids
        self.assertIn("1 boletos are no longer listed", status.message)
        self.assertNotIn("cancelled", status.message)

    def test_back_in_the_listing_clears_the_flag(self):
        self.listed._dda_pull(full=True)
        STATE["pages"] = [[make_debit(1), make_debit(2), make_debit(3)]]
        self.listed._dda_pull(full=True)
        self.assertEqual(self.flagged(), [False, False, False])

    def test_a_due_date_out_of_the_period_is_not_flagged(self):
        due = self.debits[1].date_due
        STATE["period"] = (due + timedelta(days=1), due + timedelta(days=30))
        self.listed._dda_pull(full=True)
        self.assertEqual(self.flagged(), [False, False, False])
        STATE["period"] = (due, due)
        self.listed._dda_pull(full=True)
        self.assertEqual(self.flagged(), [False, True, False])

    def test_an_unstable_listing_flags_nothing(self):
        STATE["pages"] = [[make_debit(1)], [make_debit(3)]]
        STATE["unstable"] = True
        self.listed._dda_pull(full=True)
        self.assertEqual(self.flagged(), [False, False, False])

    def test_an_empty_listing_flags_nothing(self):
        STATE["pages"] = []
        self.listed._dda_pull(full=True)
        self.assertEqual(self.flagged(), [False, False, False])

    def test_an_incremental_pull_flags_nothing(self):
        self.listed._dda_pull(full=False)
        self.assertEqual(self.flagged(), [False, False, False])

    def test_a_resumed_pull_flags_nothing(self):
        STATE["pages"] = [[make_debit(1)], [make_debit(3)]]
        self.listed.dda_last_cursor = "full||1"
        self.listed._dda_pull(full=True)
        self.assertEqual(self.flagged(), [False, False, False])

    def test_an_installment_in_a_payment_order_is_not_flagged(self):
        """Its own payment is what takes the boleto out of the listing."""
        vendor = self.make_vendor("Vendor Order", "628397580001")
        bill = self.make_bill(vendor, 102.0, self.debits[1].date_due, "9")
        line = self.payable_line(bill)
        self.debits[1].action_link(line.ids)
        self.states[1] = "linked"
        mode = self.env["account.payment.mode"].create(
            {
                "name": "Out",
                "company_id": self.company.id,
                "bank_account_link": "variable",
                "payment_method_id": self.env.ref(
                    "l10n_br_account_payment_order.payment_mode_type_cnab240_out"
                ).id,
                "payment_mode_domain": "ted",
                "payment_order_ok": True,
            }
        )
        order = self.env["account.payment.order"].create({"payment_mode_id": mode.id})
        line.create_payment_line_from_move_line(order)
        self.listed._dda_pull(full=True)
        self.assertEqual(self.flagged(), [False, False, False])
        order.action_cancel()
        self.listed._dda_pull(full=True)
        self.assertEqual(self.flagged(), [False, True, False])

    def test_unreadable_boletos_are_reported(self):
        STATE["unreadable"] = 4
        self.listed._dda_pull(full=True)
        status = self.listed.dda_sync_status_ids
        self.assertEqual(status.state, "warning")
        self.assertIn("4 unreadable boletos skipped", status.message)
