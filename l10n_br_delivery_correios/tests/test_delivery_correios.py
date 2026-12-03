# Copyright 2026 KMEE INFORMATICA LTDA
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from unittest import mock

from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase

CLIENT_PATH = (
    "odoo.addons.l10n_br_delivery_correios.models.delivery_carrier" ".CorreiosClient"
)


class TestDeliveryCorreios(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.product = cls.env["product.product"].create(
            {"name": "Correios Freight Test", "type": "service"}
        )
        cls.carrier = cls.env["delivery.carrier"].create(
            {
                "name": "Correios Test",
                "delivery_type": "correios",
                "product_id": cls.product.id,
                "correios_environment": "homologacao",
                "correios_usuario": "user",
                "correios_codigo_acesso": "code",
                "correios_cartao_postagem": "0000000000",
                "correios_servico": "03220",
            }
        )

    def test_create_forces_rate_level(self):
        """Correios carrier must never auto-ship on validation."""
        self.assertEqual(self.carrier.integration_level, "rate")

    def test_parse_price(self):
        parse = self.carrier._correios_parse_price
        self.assertEqual(parse("25,90"), 25.90)
        self.assertEqual(parse("1.234,56"), 1234.56)
        self.assertEqual(parse(""), 0.0)

    def test_service_selection_fallback(self):
        """Without synchronized services, a sensible fallback is returned."""
        self.env["correios.service"].search([]).unlink()
        selection = self.env["delivery.carrier"]._get_correios_service_selection()
        codes = dict(selection)
        self.assertIn("03220", codes)
        self.assertIn("03298", codes)

    def test_partner_payload_invalid_zip(self):
        partner = self.env["res.partner"].create({"name": "Bad ZIP", "zip": "123"})
        with self.assertRaises(UserError):
            self.carrier._correios_partner_payload(partner)

    def test_partner_payload_ok(self):
        partner = self.env["res.partner"].create(
            {
                "name": "Good Partner",
                "zip": "01310-100",
                "street_name": "Avenida Paulista",
                "street_number": "1000",
                "city": "São Paulo",
            }
        )
        payload = self.carrier._correios_partner_payload(partner)
        self.assertEqual(payload["endereco"]["cep"], "01310100")
        self.assertEqual(payload["endereco"]["logradouro"], "Avenida Paulista")
        self.assertEqual(payload["endereco"]["numero"], "1000")

    def test_get_client_requires_credentials(self):
        carrier = self.env["delivery.carrier"].create(
            {
                "name": "No creds",
                "delivery_type": "correios",
                "product_id": self.product.id,
            }
        )
        with self.assertRaises(UserError):
            carrier._correios_get_client()

    def test_get_client_authenticates(self):
        with mock.patch(CLIENT_PATH) as client_cls:
            instance = client_cls.return_value
            instance.token = "tok-123"
            instance.authenticate.return_value = {
                "token": "tok-123",
                "expiraEm": "2099-01-01T00:00:00",
                "cartaoPostagem": {"contrato": "9912345678"},
            }
            self.carrier._correios_get_client()
            instance.authenticate.assert_called_once()
        self.assertEqual(self.carrier.correios_token, "tok-123")
        self.assertEqual(self.carrier.correios_contrato, "9912345678")

    def test_rate_shipment(self):
        order = mock.MagicMock()
        order.warehouse_id.partner_id.zip = "01310-100"
        order.company_id.partner_id.zip = "01310-100"
        order.partner_shipping_id.zip = "20040-002"
        order.order_line = []
        order.amount_untaxed = 100.0
        with mock.patch(CLIENT_PATH) as client_cls:
            instance = client_cls.return_value
            instance.token = "tok"
            instance.authenticate.return_value = {
                "token": "tok",
                "expiraEm": "2099-01-01T00:00:00",
                "cartaoPostagem": {},
            }
            instance.get_price.return_value = {"pcFinal": "27,90"}
            instance.get_deadline.return_value = {"prazoEntrega": "3"}
            result = self.carrier.correios_rate_shipment(order)
        self.assertTrue(result["success"])
        self.assertEqual(result["price"], 27.90)
        self.assertIn("3", result["warning_message"])

    def test_rate_shipment_invalid_destination(self):
        order = mock.MagicMock()
        order.warehouse_id.partner_id.zip = "01310-100"
        order.partner_shipping_id.zip = "123"
        order.order_line = []
        with mock.patch(CLIENT_PATH) as client_cls:
            instance = client_cls.return_value
            instance.token = "tok"
            instance.authenticate.return_value = {
                "token": "tok",
                "expiraEm": "2099-01-01T00:00:00",
                "cartaoPostagem": {},
            }
            result = self.carrier.correios_rate_shipment(order)
        self.assertFalse(result["success"])
