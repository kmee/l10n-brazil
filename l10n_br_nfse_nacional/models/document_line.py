# Copyright 2026 Akretion - Raphaël Valyi <raphael.valyi@akretion.com>
# Copyright 2026 KMEE INFORMATICA LTDA
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

from odoo import _, api, fields
from odoo.exceptions import UserError

from odoo.addons.l10n_br_nfse.constants.currency import CURRENCY_BACEN_CODE
from odoo.addons.spec_driven_model.models import spec_models

from ..constants.nfse_nacional import NFSE_NACIONAL_SUSPENSION_TYPES

# xDescServ is TSDesc2000 in the schema: 2000 characters. The composed
# description of a real note runs around 330, so the cut is a safety net and
# not a business rule.
LIMITE_XDESCSERV = 2000


class L10nBrFiscalDocumentLine(spec_models.SpecModel):
    _name = "l10n_br_fiscal.document.line"
    _inherit = [
        "l10n_br_fiscal.document.line",
        # serv
        "nfse.10.tcserv",
        "nfse.10.tclocprest",
        "nfse.10.tccserv",
        # valores
        "nfse.10.tcinfovalores",
        "nfse.10.tcvservprest",
        "nfse.10.tcvdesccondincond",
        "nfse.10.tcinfotributacao",
        "nfse.10.tctribmunicipal",
        "nfse.10.tctribfederal",
        "nfse.10.tctriboutrospiscofins",
        "nfse.10.tctribtotal",
        "nfse.10.tctribtotalpercent",
        # comExt
        "nfse.10.tccomexterior",
    ]

    _nfse10_odoo_module = (
        "odoo.addons.l10n_br_nfse_spec.models.v1_0.tipos_complexos_v1_01"
    )
    _nfse10_binding_module = "nfelib.nfse.bindings.v1_0.tipos_complexos_v1_01"
    _nfse10_binding_type_serv = "Tcserv"
    _nfse10_binding_type_valores = "TcinfoValores"
    _nfse10_binding_type_vServPrest = "TcvservPrest"
    _nfse10_binding_type_vDescCondIncond = "TcvdescCondIncond"
    _nfse10_binding_type_trib = "TcinfoTributacao"  # TODO sure?
    _nfse10_binding_type_piscofins = "TctribOutrosPisCofins"
    _nfse10_binding_type_locPrest = "TclocPrest"
    _nfse10_binding_type_cServ = "Tccserv"
    _nfse10_binding_type_tribMun = "TctribMunicipal"
    _nfse10_binding_type_tribFed = "TctribFederal"
    _nfse10_binding_type_totTrib = "TctribTotal"
    _nfse10_binding_type_pTotTrib = "TctribTotalPercent"
    _nfse10_binding_type_comExt = "TccomExterior"

    nfse10_locPrest = fields.Many2one(
        "l10n_br_fiscal.document.line",
        compute="_compute_nfse10_self",
        string="Local Prestação",
    )
    nfse10_cServ = fields.Many2one(
        "l10n_br_fiscal.document.line",
        compute="_compute_nfse10_self",
        string="Código Serviço",
    )
    nfse10_vServPrest = fields.Many2one(
        "l10n_br_fiscal.document.line",
        compute="_compute_nfse10_self",
        string="Valores Serviço",
    )
    nfse10_vDescCondIncond = fields.Many2one(
        "l10n_br_fiscal.document.line",
        compute="_compute_nfse10_self",
        string="Descontos",
    )
    nfse10_trib = fields.Many2one(
        "l10n_br_fiscal.document.line",
        compute="_compute_nfse10_self",
        string="Tributação",
    )
    nfse10_tribMun = fields.Many2one(
        "l10n_br_fiscal.document.line",
        compute="_compute_nfse10_self",
        string="Tributos Municipais",
    )
    nfse10_tribFed = fields.Many2one(
        "l10n_br_fiscal.document.line",
        compute="_compute_nfse10_self",
        string="Tributos Federais",
    )
    nfse10_piscofins = fields.Many2one(
        "l10n_br_fiscal.document.line",
        compute="_compute_nfse10_self",
        string="PIS/COFINS",
    )
    nfse10_totTrib = fields.Many2one(
        "l10n_br_fiscal.document.line",
        compute="_compute_nfse10_self",
        string="Total Tributos",
    )
    nfse10_comExt = fields.Many2one(
        "l10n_br_fiscal.document.line",
        compute="_compute_nfse10_com_ext",
        string="Comércio Exterior",
    )

    # Fields mapped to tags
    # Where the service is PERFORMED, not where the ISSQN taxable event is:
    # see issqn_service_city_id in l10n_br_fiscal. It used to be related to the
    # taxable event, which falls back to the company city when there is no
    # municipal code, and that is why the note always went out with the
    # issuer's city.
    nfse10_cLocPrestacao = fields.Char(related="issqn_service_city_id.ibge_code")
    # The NFSe schema patterns only accept the unmasked codes: the fiscal
    # tables store them formatted (17.09.01, 1.1404.43.00) for the UI.
    nfse10_cTribNac = fields.Char(related="national_taxation_code_id.code_unmasked")
    nfse10_cTribMun = fields.Char(related="city_taxation_code_id.code_unmasked")
    nfse10_cNBS = fields.Char(related="nbs_id.code_unmasked")

    # The NFS-e has no per item additional information tag: what the note
    # carries about the service is xDescServ and nothing else. Customers do
    # ask for the measurement report, the contract, the order, the period, the
    # cost center, the due date and the bank details in there.
    #
    # The line's `additional_data` is already the rendered text of the fiscal
    # line comments (l10n_br_fiscal.comment whose object is the line), Jinja
    # templates with `doc` and `item` in the context, configured on the
    # operation line itself. `manual_additional_data` joins the same rendering
    # for the part that changes per note. Only the wire to xDescServ was
    # missing.
    #
    # Composed text REPLACES the name instead of being appended to it: the
    # real note does not prefix the product name, and a template that wants it
    # writes ${item.name}. With no comment at all it falls back to the line
    # name, which is today's behavior.
    nfse10_xDescServ = fields.Char(compute="_compute_nfse10_xdescserv")

    def _nfse10_declared_lines(self):
        """Lines whose amounts this line declares in the DPS.

        The DPS holds a single service. When the company declares all the lines
        in it, the line the service comes from answers for the whole document;
        any other line, and every line off that option, answers for itself.
        """
        self.ensure_one()
        document = self.document_id
        if (
            document
            and document.company_id.nfse_nacional_concat_lines
            and document._nfse10_service_line() == self
        ):
            return document.fiscal_line_ids
        return self

    def _nfse10_total(self, field_name):
        return sum(self._nfse10_declared_lines().mapped(field_name))

    def _nfse10_weighted_percent(self, get_percent):
        """Rate of the declared service: a rate is averaged, not summed.

        Weighted by the value of the lines. A discount given as a line reduces
        the amounts but is not a service with its own rate.
        """
        self.ensure_one()
        lines = self._nfse10_declared_lines()
        if len(lines) > 1:
            lines = self.document_id._nfse10_service_lines()
        total = sum(lines.mapped("price_gross"))
        if len(lines) < 2 or not total:
            return get_percent(self) or 0.0
        return (
            sum(line.price_gross * (get_percent(line) or 0.0) for line in lines) / total
        )

    def _nfse10_service_codes(self):
        """Codes the DPS declares once for its single service.

        They describe the service, not an amount: they can neither be summed
        nor averaged, so the lines of a document must agree on them.
        """
        self.ensure_one()
        benefit = self.city_taxation_code_id.nfse_benefit_code
        return {
            "cTribNac": self.nfse10_cTribNac or None,
            # Read from the line and not from nfse10_cTribMun: a city whose code
            # does not fit the national schema leaves that tag empty and sends
            # the code of the document by its own means (NotaControl).
            "cTribMun": self.city_taxation_code_id.code_unmasked or None,
            "cNBS": self.nfse10_cNBS or None,
            "cLocPrestacao": self.nfse10_cLocPrestacao or None,
            "tribISSQN": self.nfse10_tribISSQN,
            "tpSusp": NFSE_NACIONAL_SUSPENSION_TYPES.get(self.issqn_eligibility, "0"),
            "pRedBCBM": f"{self.issqn_reduction:.2f}" if benefit else None,
            "PIS/COFINS CST": self.nfse10_CST,
            "RTC cClassTrib": self.tax_classification_id.code or None,
            "RTC CST": (self.ibs_cst_id or self.cbs_cst_id).code or None,
            "RTC cIndOp": self.operation_indicator_id.code or None,
        }

    def _nfse10_description(self):
        self.ensure_one()
        return (self.additional_data or "").strip() or (self.name or "").strip()

    @api.depends("name", "additional_data")
    def _compute_nfse10_xdescserv(self):
        for rec in self:
            lines = rec._nfse10_declared_lines()
            if len(lines) > 1:
                lines = rec.document_id._nfse10_service_lines() or rec
            text = "\n".join(
                filter(None, (line._nfse10_description() for line in lines))
            )
            rec.nfse10_xDescServ = text[:LIMITE_XDESCSERV].rstrip() or False

    nfse10_vServ = fields.Char(compute="_compute_nfse10_valores")
    nfse10_vDescIncond = fields.Char(compute="_compute_nfse10_valores")
    nfse10_vDescCond = fields.Char(compute="_compute_nfse10_valores")

    nfse10_tribISSQN = fields.Selection(compute="_compute_nfse10_trib_issqn")
    nfse10_tpRetISSQN = fields.Selection(compute="_compute_nfse10_trib_mun")
    nfse10_pAliq = fields.Char(compute="_compute_nfse10_trib_mun")

    nfse10_vRetCP = fields.Char(compute="_compute_nfse10_trib_fed")
    nfse10_vRetIRRF = fields.Char(compute="_compute_nfse10_trib_fed")
    nfse10_vRetCSLL = fields.Char(compute="_compute_nfse10_trib_fed")

    nfse10_CST = fields.Selection(compute="_compute_nfse10_pis_cofins")
    nfse10_vBCPisCofins = fields.Char(compute="_compute_nfse10_pis_cofins")
    nfse10_pAliqPis = fields.Char(compute="_compute_nfse10_pis_cofins")
    nfse10_pAliqCofins = fields.Char(compute="_compute_nfse10_pis_cofins")
    nfse10_vPis = fields.Char(compute="_compute_nfse10_pis_cofins")
    nfse10_vCofins = fields.Char(compute="_compute_nfse10_pis_cofins")
    nfse10_tpRetPisCofins = fields.Selection(compute="_compute_nfse10_pis_cofins")

    nfse10_mdPrestacao = fields.Selection(compute="_compute_nfse10_com_ext")
    nfse10_vincPrest = fields.Selection(compute="_compute_nfse10_com_ext")
    nfse10_tpMoeda = fields.Char(compute="_compute_nfse10_com_ext")
    nfse10_vServMoeda = fields.Char(compute="_compute_nfse10_com_ext")
    nfse10_mecAFComexP = fields.Selection(compute="_compute_nfse10_com_ext")
    nfse10_mecAFComexT = fields.Selection(compute="_compute_nfse10_com_ext")
    nfse10_movTempBens = fields.Selection(compute="_compute_nfse10_com_ext")
    nfse10_mdic = fields.Selection(compute="_compute_nfse10_com_ext")

    nfse10_indTotTrib = fields.Selection(compute="_compute_nfse10_tot_trib")
    nfse10_pTotTribSN = fields.Char(compute="_compute_nfse10_tot_trib")
    nfse10_pTotTrib = fields.Many2one(
        "l10n_br_fiscal.document.line",
        compute="_compute_nfse10_tot_trib",
        string="Percentual Total de Tributos",
    )
    nfse10_pTotTribFed = fields.Char(compute="_compute_nfse10_tot_trib")
    nfse10_pTotTribEst = fields.Char(compute="_compute_nfse10_tot_trib")
    nfse10_pTotTribMun = fields.Char(compute="_compute_nfse10_tot_trib")

    @api.depends("discount_value", "issqn_desc_cond_amount")
    def _compute_nfse10_self(self):
        for rec in self:
            rec.nfse10_locPrest = rec.id
            rec.nfse10_cServ = rec.id
            rec.nfse10_vServPrest = rec.id
            # Optional group: pointing it at the record always serializes an
            # empty <vDescCondIncond/>, because both children are False when
            # there is no discount, and an empty tag is refused by the XSD.
            rec.nfse10_vDescCondIncond = (
                rec.id
                if (
                    rec._nfse10_total("discount_value")
                    or rec._nfse10_total("issqn_desc_cond_amount")
                )
                else False
            )
            rec.nfse10_trib = rec.id
            rec.nfse10_tribMun = rec.id
            rec.nfse10_tribFed = rec.id
            rec.nfse10_piscofins = rec.id
            rec.nfse10_totTrib = rec.id

    @api.depends("price_gross", "discount_value", "issqn_desc_cond_amount")
    def _compute_nfse10_valores(self):
        for rec in self:
            # The DPS is always in reais: the value of a line of an invoice in
            # foreign currency is converted, and the original amount goes to
            # comExt/vServMoeda.
            _currency, rate = rec._nfse10_foreign_currency_rate()
            price_gross = round(rec._nfse10_total("price_gross") * rate, 2)
            discount = round(rec._nfse10_total("discount_value") * rate, 2)
            desc_cond = round(rec._nfse10_total("issqn_desc_cond_amount") * rate, 2)
            rec.nfse10_vServ = f"{price_gross:.2f}" if price_gross else False
            rec.nfse10_vDescIncond = f"{discount:.2f}" if discount else False
            rec.nfse10_vDescCond = f"{desc_cond:.2f}" if desc_cond else False

    def _nfse10_foreign_currency_rate(self):
        """Invoice currency and its rate to reais (see l10n_br_nfse)."""
        self.ensure_one()
        if not self.document_id:
            return self.env["res.currency"], 1.0
        return self.document_id._nfse_foreign_currency_rate()

    def _nfse10_needs_foreign_trade(self):
        """The DPS must carry the comExt group (rule E0330) when the ISSQN is
        declared as export of service (tribISSQN 3) or when the taker is
        abroad."""
        self.ensure_one()
        partner = self.document_id.partner_id
        return self.nfse10_tribISSQN == "3" or bool(
            partner and partner._nfse10_is_abroad()
        )

    @api.depends(
        "price_gross",
        "issqn_eligibility",
        "issqn_tax_id",
        "document_id.partner_id.country_id",
        "document_id.nfse_foreign_trade_mode",
        "document_id.nfse_foreign_trade_link",
        "document_id.nfse_foreign_trade_support_provider",
        "document_id.nfse_foreign_trade_support_recipient",
    )
    def _compute_nfse10_com_ext(self):
        for rec in self:
            rec.nfse10_comExt = False
            rec.nfse10_mdPrestacao = False
            rec.nfse10_vincPrest = False
            rec.nfse10_tpMoeda = False
            rec.nfse10_vServMoeda = False
            rec.nfse10_mecAFComexP = False
            rec.nfse10_mecAFComexT = False
            rec.nfse10_movTempBens = False
            rec.nfse10_mdic = False
            if not rec.document_id or not rec._nfse10_needs_foreign_trade():
                continue
            document = rec.document_id
            currency, _rate = rec._nfse10_foreign_currency_rate()
            if currency:
                code = CURRENCY_BACEN_CODE.get(currency.name)
            else:
                # Invoice in reais: the transaction currency is the BRL (790).
                code = CURRENCY_BACEN_CODE["BRL"]
            amount = rec._nfse10_total("price_gross")
            rec.nfse10_comExt = rec.id
            rec.nfse10_mdPrestacao = document.nfse_foreign_trade_mode or "1"
            rec.nfse10_vincPrest = document.nfse_foreign_trade_link or "0"
            rec.nfse10_tpMoeda = code
            rec.nfse10_vServMoeda = f"{round(amount, 2):.2f}"
            rec.nfse10_mecAFComexP = (
                document.nfse_foreign_trade_support_provider or "01"
            )
            rec.nfse10_mecAFComexT = (
                document.nfse_foreign_trade_support_recipient or "01"
            )
            # 1 = not linked to temporary movement of goods, 0 = not sent to MDIC
            rec.nfse10_movTempBens = "1"
            rec.nfse10_mdic = "0"

    @api.depends("issqn_tax_id", "issqn_eligibility")
    def _compute_nfse10_trib_issqn(self):
        # Only the export and immunity values of issqn_eligibility are taken.
        # Non-incidence (such as the rental of movable goods, STF SV 31) comes
        # from the ISSQN NT tax of the fiscal operation.
        issqn_nt = self.env.ref("l10n_br_fiscal.tax_issqn_nt", False)
        for rec in self:
            if rec.issqn_eligibility == "4":
                rec.nfse10_tribISSQN = "3"
            elif rec.issqn_eligibility == "5":
                rec.nfse10_tribISSQN = "2"
            elif issqn_nt and rec.issqn_tax_id == issqn_nt:
                rec.nfse10_tribISSQN = "4"
            else:
                rec.nfse10_tribISSQN = "1"

    @api.depends("issqn_wh_value")
    def _compute_nfse10_trib_mun(self):
        # pAliq is optional in the XSD and, for a municipality that joined the
        # national system, the ADN takes the ISSQN rate from its own municipal
        # parameters. Informing it anyway is refused by business rules such as
        # E0625 (rate informed without ISSQN withholding), so it is left out.
        for rec in self:
            rec.nfse10_pAliq = False
            rec.nfse10_tpRetISSQN = (
                "2" if rec._nfse10_total("issqn_wh_value") > 0 else "1"
            )

    @api.depends("inss_wh_value", "irpj_wh_value", "csll_wh_value")
    def _compute_nfse10_trib_fed(self):
        for rec in self:
            inss = rec._nfse10_total("inss_wh_value")
            irpj = rec._nfse10_total("irpj_wh_value")
            csll = rec._nfse10_total("csll_wh_value")
            rec.nfse10_vRetCP = f"{inss:.2f}" if inss else False
            rec.nfse10_vRetIRRF = f"{irpj:.2f}" if irpj else False
            rec.nfse10_vRetCSLL = f"{csll:.2f}" if csll else False

    @api.depends(
        "pis_cst_code",
        "pis_base",
        "cofins_base",
        "pis_percent",
        "cofins_percent",
        "pis_value",
        "cofins_value",
        "pis_wh_value",
        "cofins_wh_value",
    )
    def _compute_nfse10_pis_cofins(self):
        valid_cst = dict(self._fields["nfse10_CST"].selection)
        for rec in self:
            cst = rec.pis_cst_code
            rec.nfse10_CST = cst if cst in valid_cst else "00"
            base = sum(
                line.pis_base or line.cofins_base or 0.0
                for line in rec._nfse10_declared_lines()
            )
            pis_percent = rec._nfse10_weighted_percent(lambda line: line.pis_percent)
            cofins_percent = rec._nfse10_weighted_percent(
                lambda line: line.cofins_percent
            )
            pis_value = rec._nfse10_total("pis_value")
            cofins_value = rec._nfse10_total("cofins_value")
            rec.nfse10_vBCPisCofins = f"{base:.2f}" if base else False
            rec.nfse10_pAliqPis = f"{pis_percent:.2f}" if pis_percent else False
            rec.nfse10_pAliqCofins = (
                f"{cofins_percent:.2f}" if cofins_percent else False
            )
            rec.nfse10_vPis = f"{pis_value:.2f}" if pis_value else False
            rec.nfse10_vCofins = f"{cofins_value:.2f}" if cofins_value else False
            rec.nfse10_tpRetPisCofins = (
                "1"
                if (
                    rec._nfse10_total("pis_wh_value")
                    or rec._nfse10_total("cofins_wh_value")
                )
                else "2"
            )

    @api.depends(
        "company_id.tax_framework",
        "company_id.simplified_tax_range_id.total_tax_percent",
        "pis_percent",
        "cofins_percent",
        "irpj_percent",
        "csll_percent",
        "inss_percent",
        "issqn_percent",
    )
    def _compute_nfse10_tot_trib(self):
        # totTrib is a mandatory xs:choice among vTotTrib, pTotTrib, indTotTrib
        # and pTotTribSN. The national environment refuses indTotTrib and
        # pTotTribSN for a company outside the Simples Nacional (E0713), which
        # informs the approximate burden in pTotTrib instead.
        for rec in self:
            burden = rec._nfse_approximate_tax_burden_from_taxes()
            if burden["simples"]:
                percent = burden["simples_percent"]
                rec.nfse10_indTotTrib = False if percent else "0"
                rec.nfse10_pTotTribSN = f"{percent:.2f}" if percent else False
                rec.nfse10_pTotTrib = False
                rec.nfse10_pTotTribFed = False
                rec.nfse10_pTotTribEst = False
                rec.nfse10_pTotTribMun = False
            else:
                rec.nfse10_indTotTrib = False
                rec.nfse10_pTotTribSN = False
                rec.nfse10_pTotTrib = rec.id
                federal, state, municipal = (
                    rec._nfse10_weighted_percent(
                        lambda line, key=key: (
                            line._nfse_approximate_tax_burden_from_taxes()[key]
                        )
                    )
                    for key in ("federal_percent", "state_percent", "municipal_percent")
                )
                rec.nfse10_pTotTribFed = f"{federal:.2f}"
                rec.nfse10_pTotTribEst = f"{state:.2f}"
                rec.nfse10_pTotTribMun = f"{municipal:.2f}"

    def _export_tag_nfse_10_exigsusp(self, xsd_fields, class_obj, export_dict):
        suspension = NFSE_NACIONAL_SUSPENSION_TYPES.get(self.issqn_eligibility)
        # E0585: the suspension is only declared for a taxable service
        if not suspension or self.nfse10_tribISSQN != "1":
            return
        process = self.company_id.nfse_suspension_process
        if not process:
            raise UserError(
                _(
                    "The ISSQN of %(line)s is suspended: inform the suspension "
                    "process in the company %(company)s.",
                    line=self.name,
                    company=self.company_id.name,
                )
            )
        export_dict.update(tpSusp=suspension, nProcesso=process)

    def _export_tag_nfse_10_bm(self, xsd_fields, class_obj, export_dict):
        code = self.city_taxation_code_id
        company = self.company_id
        # E0533, E0534 and E0535: taxable service, provider not MEI, no special regime
        if (
            not code.nfse_benefit_code
            or self.nfse10_tribISSQN != "1"
            or company.nfse10_opSimpNac == "2"
            or (company.nfse10_regEspTrib or "0") != "0"
        ):
            return
        export_dict["nBM"] = code.nfse_benefit_code
        if code.nfse_benefit_type == "2" and self.issqn_reduction:
            export_dict["pRedBCBM"] = f"{self.issqn_reduction:.2f}"
        elif code.nfse_benefit_type == "3" and self.issqn_reduction:
            base = self._nfse10_total("price_gross") - self._nfse10_total(
                "discount_value"
            )
            reduction = base * self.issqn_reduction
            export_dict["vRedBCBM"] = f"{reduction / 100:.2f}"

    def _export_many2one(self, field_name, xsd_required, class_obj=None):
        internal_stack_mappings = [
            "nfse10_locPrest",
            "nfse10_cServ",
            "nfse10_vServPrest",
            "nfse10_vDescCondIncond",
            "nfse10_trib",
            "nfse10_tribMun",
            "nfse10_tribFed",
            "nfse10_piscofins",
            "nfse10_totTrib",
            "nfse10_pTotTrib",
        ]
        if field_name in internal_stack_mappings:
            return self._build_binding(
                class_name=class_obj._fields[field_name].comodel_name,
                field_name=field_name,
            )
        return super()._export_many2one(field_name, xsd_required, class_obj)
