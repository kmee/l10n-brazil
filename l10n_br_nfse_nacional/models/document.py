# Copyright 2026 Akretion - Raphaël Valyi <raphael.valyi@akretion.com>
# Copyright 2026 KMEE INFORMATICA LTDA
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

import base64
import gzip
import logging
import os
import re
import tempfile
import unicodedata

import pytz
from nfelib import CommonMixin
from nfelib.nfse.bindings.v1_0.dps_v1_01 import Dps
from nfelib.nfse.bindings.v1_0.ped_reg_evento_v1_01 import PedRegEvento
from nfelib.nfse.bindings.v1_0.tipos_complexos_v1_01 import (
    TcrtcinfoTribIbscbs,
    TcrtcinfoValoresIbscbs,
)
from nfelib.nfse.bindings.v1_0.tipos_eventos_v1_01 import (
    TcinfPedReg,
    Te101101,
    Te101101XDesc,
)
from requests.exceptions import RequestException

from odoo import _, api, fields
from odoo.exceptions import UserError

from odoo.addons.l10n_br_fiscal.constants.fiscal import (
    DOCUMENT_ISSUER_COMPANY,
    EVENT_ENV_HML,
    EVENT_ENV_PROD,
    MODELO_FISCAL_NFSE,
    PROCESSADOR_OCA,
    SITUACAO_EDOC_AUTORIZADA,
    SITUACAO_EDOC_CANCELADA,
    SITUACAO_EDOC_REJEITADA,
)
from odoo.addons.spec_driven_model.models import spec_models

from ..constants.nfse_nacional import (
    ADN_BASE_URL,
    DANFSE_NACIONAL_TEMPLATE,
    NFSE_NACIONAL_CANCEL_EVENT,
    NFSE_NACIONAL_CANCEL_OFICIO_EVENT,
    NFSE_NACIONAL_CANCEL_REASON_MAX,
    NFSE_NACIONAL_CANCEL_REASON_MIN,
    NFSE_NACIONAL_REPLACE_MOTIVES,
    PROVEDOR_NFSE_NACIONAL,
)
from ..transport.adn_rest import AdnRestClient

BRAZIL_TZ = pytz.timezone("America/Sao_Paulo")

# TSDescInfCompl (infoCompl/xInfComp) derives from TSString, whose pattern is
# [!-ÿ]{1}[ -ÿ]{0,}[!-ÿ]{1}|[!-ÿ]{1}: Latin-1 only, no line break, no tab, and
# no leading/trailing space. A single printable character is valid (minLength 1).
# Look-alikes are transliterated, the rest is dropped.
XINFCOMP_MAX_LENGTH = 2000
_INFO_COMPL_INVALID = re.compile(r"[^ -~\u00a1-\u00ff]")
_INFO_COMPL_TRANSLATE = str.maketrans(
    {
        "\u2013": "-",  # en dash
        "\u2014": "-",  # em dash
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
    }
)


def _info_compl_char(char):
    """Keep a valid char, else its NFKD form without marks, else nothing."""
    if not _INFO_COMPL_INVALID.match(char):
        return char
    decomposed = unicodedata.normalize("NFKD", char)
    decomposed = "".join(c for c in decomposed if not unicodedata.combining(c))
    return "".join(c for c in decomposed if not _INFO_COMPL_INVALID.match(c))


def clean_info_compl(text):
    """Make free text fit the xInfComp pattern: one line, Latin-1 printable."""
    text = re.sub(r"\s+", " ", text or "").translate(_INFO_COMPL_TRANSLATE)
    return "".join(_info_compl_char(c) for c in text).strip()


_logger = logging.getLogger(__name__)


def filter_nfse_nacional(record):
    return (
        record.processador_edoc == PROCESSADOR_OCA
        and record.document_type_id.code == MODELO_FISCAL_NFSE
        and record.company_id.provedor_nfse == PROVEDOR_NFSE_NACIONAL
    )


class L10nBrFiscalDocument(spec_models.SpecModel):
    _name = "l10n_br_fiscal.document"
    _inherit = [
        "l10n_br_fiscal.document",
        #        "nfse.10.tcinfnfse",
        "nfse.10.tcdps",
        "nfse.10.tcinfdps",
    ]

    _nfse10_odoo_module = (
        "odoo.addons.l10n_br_nfse_spec.models.v1_0.tipos_complexos_v1_01"
    )
    _nfse10_binding_module = "nfelib.nfse.bindings.v1_0.tipos_complexos_v1_01"
    _nfse10_binding_type = "TcinfDps"  # Tcdps"
    #    _nfse10_binding_module = "nfelib.nfse.bindings.v1_0.dps_v1_01"
    #    _nfse10_binding_type = "Dps" #Tcdps"

    nfse10_infDPS = fields.Many2one(
        "l10n_br_fiscal.document", compute="_compute_nfse10_self"
    )

    nfse10_Id = fields.Char(compute="_compute_nfse10_id")
    nfse10_tpAmb = fields.Selection(related="nfse_environment")
    nfse10_dhEmi = fields.Char(compute="_compute_nfse10_dates")
    nfse10_verAplic = fields.Char(default="Odoo OCA")
    nfse10_serie = fields.Char(related="document_serie")
    nfse10_nDPS = fields.Char(related="document_number")
    nfse10_dCompet = fields.Char(compute="_compute_nfse10_dates")
    nfse10_tpEmit = fields.Selection(default="1")
    # Leiaute 1.04.01 (NT 009) moved finNFSe from the IBSCBS group to infDPS,
    # where it is mandatory. The schema only allows "0" (regular NFS-e): a
    # substitution is declared by its own subst group.
    nfse10_finNFSe = fields.Selection(default="0")
    nfse10_cLocEmi = fields.Char(related="company_id.partner_id.city_id.ibge_code")

    nfse10_prest = fields.Many2one("res.company", related="company_id")
    nfse10_toma = fields.Many2one("res.partner", compute="_compute_nfse10_toma")
    nfse10_interm = fields.Many2one("res.partner")

    nfse10_serv = fields.Many2one(
        "l10n_br_fiscal.document.line", compute="_compute_nfse10_serv_valores"
    )
    nfse10_valores = fields.Many2one(
        "l10n_br_fiscal.document.line", compute="_compute_nfse10_serv_valores"
    )

    nfse_provedor = fields.Selection(related="company_id.provedor_nfse")
    nfse_replace_motive = fields.Selection(
        NFSE_NACIONAL_REPLACE_MOTIVES,
        string="Replacement Motive",
        default="99",
        copy=False,
        help="cMotivo of the subst group of the DPS, used when this NFS-e "
        "replaces another one.",
    )
    nfse_replace_reason = fields.Char(
        string="Replacement Description",
        size=255,
        copy=False,
        help="xMotivo of the subst group of the DPS (at least 15 characters).",
    )
    nfse_key = fields.Char(
        string="NFS-e Access Key", size=50, copy=False, readonly=True
    )
    nfse_number = fields.Char(string="NFS-e Number", copy=False, readonly=True)
    nfse_protocol = fields.Char(string="NFS-e Protocol", copy=False, readonly=True)
    edoc_error_message = fields.Text(readonly=True, copy=False)

    def _compute_nfse10_self(self):
        for rec in self:
            rec.nfse10_infDPS = rec.id

    @staticmethod
    def _nfse10_taker_identified(partner):
        return bool(partner.cnpj_cpf_stripped or partner.nfse10_cNaoNIF)

    @staticmethod
    def _nfse10_taker_declared(partner):
        """Whether the customer is actually identified, for the optional check.

        A foreign customer always exports a taker (cNaoNIF defaults to 1 when
        nothing is filled in), so the DPS-side test is not enough here: it
        needs the NIF or an explicit reason for its absence.
        """
        if partner.cnpj_cpf_stripped:
            return True
        if partner._nfse10_is_abroad():
            return bool(partner.nfse10_NIF or partner.nif_motive_absence)
        return False

    @api.depends(
        "partner_id.cnpj_cpf_stripped",
        "partner_id.nfse10_cNaoNIF",
    )
    def _compute_nfse10_toma(self):
        for rec in self:
            partner = rec.partner_id
            identified = rec._nfse10_taker_identified(partner)
            rec.nfse10_toma = partner.id if identified else False

    def _check_nfse10_taker(self):
        """Optionally require an identified taker on issued NFS-e Nacional.

        Only enforced when the company enables
        ``nfse_nacional_require_taker`` (default off). Without a CNPJ/CPF and
        without a reason for the missing NIF, the <toma> group is left out of
        the DPS. The XSD allows that (toma minOccurs="0"), so the ADN does not
        refuse the note: it is issued without a taker. A company that does not
        want that can ask to stop before numbering. Received/imported notes
        are not checked.
        """
        issued = self.filtered(
            lambda r: filter_nfse_nacional(r)
            and r.issuer == DOCUMENT_ISSUER_COMPANY
            and r.company_id.nfse_nacional_require_taker
        )
        for rec in issued:
            partner = rec.partner_id
            if rec._nfse10_taker_declared(partner):
                continue
            raise UserError(
                _(
                    "The customer %(partner)s has no CNPJ/CPF, so the NFS-e "
                    "Nacional of %(document)s would be issued without a taker. "
                    "Fill in the CNPJ/CPF of the customer (or, for a foreign "
                    "customer, the NIF or the reason for its absence) before "
                    "confirming or sending the document.",
                    partner=partner.display_name or _("(empty)"),
                    document=rec.display_name,
                )
            )

    def action_document_confirm(self):
        self._check_nfse10_taker()
        return super().action_document_confirm()

    @api.depends("document_key")
    def _compute_nfse10_id(self):
        for rec in self:
            rec.nfse10_Id = f"DPS{rec.document_key}" if rec.document_key else False

    @api.depends("document_date", "date_in_out")
    def _compute_nfse10_dates(self):
        for rec in self:
            if rec.document_date:
                local_dt = pytz.utc.localize(rec.document_date).astimezone(BRAZIL_TZ)
                rec.nfse10_dhEmi = local_dt.isoformat(timespec="seconds")
                rec.nfse10_dCompet = local_dt.strftime("%Y-%m-%d")
            else:
                rec.nfse10_dhEmi = False
                rec.nfse10_dCompet = False

    @api.depends("fiscal_line_ids")
    def _compute_nfse10_serv_valores(self):
        for rec in self:
            if rec.fiscal_line_ids:
                rec.nfse10_serv = rec.fiscal_line_ids[0].id
                rec.nfse10_valores = rec.fiscal_line_ids[0].id
            else:
                rec.nfse10_serv = False
                rec.nfse10_valores = False

    def _export_many2one(self, field_name, xsd_required, class_obj=None):
        if field_name == "nfse10_infDPS":
            return self._build_binding(
                class_name=class_obj._fields[field_name].comodel_name
            )
        return super()._export_many2one(field_name, xsd_required, class_obj)

    ##########################
    # NFS-e tag: IBSCBS
    # Inverse Methods
    ##########################

    def _export_tag_nfse_10_ibscbs(self, xsd_fields, class_obj, export_dict):
        """Export the IBSCBS group declared in the DPS (leiaute 1.04.01, RTC).

        Dispatched by spec_driven_model through the per tag hooks while
        exporting the nfse10_IBSCBS field of the nfse.10.tcinfdps class: its
        comodel is the reusable nfse.10.tcrtcinfoibscbs type, so the class
        name dispatch would not match the IBSCBS tag name. The nested group is
        built here instead of relying on self stacking fields because the
        valores and trib tags of the DPS (nfse.10.tcinfovalores and
        nfse.10.tcinfotributacao) already hold those field names on the
        document.

        The classification (CST and cClassTrib) and the operation indicator
        (cIndOp) come from the line, exactly like the NF-e IBSCBS group; the
        amounts of the group are declared by the Sefin in the NFS-e, not in
        the DPS. Leiaute 1.04.01 (NT 009) keeps CST and cClassTrib directly
        under valores/trib: the gIBSCBS group below them only carries the
        credit presumption, regular taxation and deferred amounts.
        """
        if not self._nfse_export_ibscbs():
            return
        line = self._nfse_ibscbs_line()
        # indDest = "0" (the recipient is the tomador identified in the
        # NFS-e) comes with the dest group, which is not exported yet: it
        # stays a constant instead of a new document field holding a single
        # possible value for the documents this module emits.
        export_dict.update(
            cIndOp=line.operation_indicator_id.code,
            indDest="0",
            valores=TcrtcinfoValoresIbscbs(
                trib=TcrtcinfoTribIbscbs(
                    CST=line.ibs_cst_id.code or line.cbs_cst_id.code,
                    cClassTrib=line.tax_classification_id.code,
                )
            ),
        )

    def _export_tag_nfse_10_infocompl(self, xsd_fields, class_obj, export_dict):
        """Export serv/infoCompl: the additional data of the document.

        The fiscal and the customer additional data are joined in xInfComp.
        The group is left out when there is no text the schema accepts.
        """
        self.ensure_one()
        parts = [
            clean_info_compl(text)
            for text in (self.fiscal_additional_data, self.customer_additional_data)
        ]
        text = " - ".join(part for part in parts if part)[:XINFCOMP_MAX_LENGTH].strip()
        if text:
            export_dict.update(xInfComp=text)

    def _export_tag_nfse_10_subst(self, xsd_fields, class_obj, export_dict):
        """Export the subst group of the DPS: the NFS-e this one replaces.

        The city hall (or the ADN) authorizes the new NFS-e and registers the
        replacement event on the old one, so there is no cancellation request.
        """
        old = self.nfse_replaced_document_id
        if not old:
            return
        if not old.nfse_key:
            raise UserError(
                _(
                    "The NFS-e %(document)s has no access key: it cannot be replaced.",
                    document=old.display_name,
                )
            )
        export_dict.update(
            chSubstda=old.nfse_key,
            cMotivo=self.nfse_replace_motive or "99",
            xMotivo=self.nfse_replace_reason or _("NFS-e replaced to correct its data"),
        )

    def _compute_nfse_replace_supported(self):
        result = super()._compute_nfse_replace_supported()
        self.filtered(filter_nfse_nacional).nfse_replace_supported = True
        return result

    def import_binding_nfse(self, binding, edoc_type="in", dry_run=False):
        if hasattr(binding, "DPS"):
            binding = binding.DPS
        document = (
            self.env["nfse.10.tcdps"]
            .with_context(tracking_disable=True, edoc_type=edoc_type)
            .build_from_binding("nfse", "10", binding.infDPS, dry_run=dry_run)
        )
        return document

    @api.constrains("document_key")
    def _check_key(self):  # TODO required??
        """
        Bypass the 44-digit ChaveEdoc validation for NFS-e Nacional.
        DPS uses 42 digits and NFS-e uses 50 digits, which breaks the
        standard validation.
        """
        nfse_nacional_docs = self.filtered(
            lambda r: r.document_type_id
            and r.document_type_id.code == MODELO_FISCAL_NFSE
        )
        other_docs = self - nfse_nacional_docs

        # Only call the strict l10n_br_fiscal validation on NFe/CTe/MDFe
        if other_docs:
            return super(L10nBrFiscalDocument, other_docs)._check_key()

    def _processador_erpbrasil_nfse(self):
        # The ADN is not a municipal provider of erpbrasil.edoc.
        if self.filtered(filter_nfse_nacional):
            return None
        return super()._processador_erpbrasil_nfse()

    def _serialize(self, edocs):
        edocs = super()._serialize(edocs)
        for record in self.filtered(filter_nfse_nacional):
            inf_dps = record._build_binding("nfse", "10")
            nfse = Dps(infDPS=inf_dps, versao="1.00", signature=None)
            edocs.append(nfse)
        return edocs

    def _document_export(self, pretty_print=True):
        result = super()._document_export()
        for record in self.filtered(filter_nfse_nacional):
            edoc = record.serialize()[0]
            xml_file = edoc.to_xml()
            if (
                record.authorization_event_id
                and record.authorization_event_id.state == "draft"
            ):
                record.sudo().authorization_event_id.unlink()
            event_id = record.event_ids.create_event_save_xml(
                company_id=record.company_id,
                environment=record._nfse_nacional_event_env(),
                event_type="0",
                xml_file=xml_file,
                document_id=record,
            )
            record.authorization_event_id = event_id
            certificate = record.company_id._get_br_certificate()
            signed_xml = edoc.sign_xml(
                xml_file,
                certificate.with_context(bin_size=False).content,
                certificate.pkcs12_password,
                edoc.infDPS.Id,
            )
            record._validate_xml(signed_xml)
        return result

    def _validate_xml(self, xml_file):
        self.ensure_one()
        if not self.filtered(filter_nfse_nacional):
            return super()._validate_xml(xml_file)
        erros = "\n".join(Dps.schema_validation(xml_file))
        self.write({"xml_error_message": erros or False})

    def _nfse_nacional_event_env(self):
        self.ensure_one()
        if self.nfse_environment == "1":
            return EVENT_ENV_PROD
        return EVENT_ENV_HML

    def _document_number(self):
        """Assign the DPS number and its access key.

        The shared implementation routes NFS-e numbering to ``rps_number``
        because municipal NFS-e is issued out of an RPS. NFS-e Nacional has
        no RPS: the number the issuer assigns is ``nDPS`` itself, and the
        DPS access key has 42 digits instead of the 44 of an NF-e.
        """
        result = super()._document_number()
        if not filter_nfse_nacional(self):
            return result
        if self.issuer != DOCUMENT_ISSUER_COMPANY:
            return result
        if not self.document_number and self.rps_number:
            self.document_number = self.rps_number
        if self.document_number and not self.document_key:
            self._nfse_nacional_generate_key()
        return result

    def _nfse_nacional_generate_key(self):
        """Build the 42 digit DPS key: city, issuer type, CNPJ/CPF,
        series and number."""
        self.ensure_one()
        partner = self.company_id.partner_id
        city_code = (partner.city_id.ibge_code or "").zfill(7)
        cnpj_cpf = partner.cnpj_cpf_stripped or ""
        issuer_type = "2" if len(cnpj_cpf) == 14 else "1"
        series = (self.document_serie or "").zfill(5)
        number = str(self.document_number or "").zfill(15)
        self.document_key = "".join(
            [city_code, issuer_type, cnpj_cpf.zfill(14), series, number]
        )

    def _eletronic_document_send(self):
        self._check_nfse10_taker()
        result = super()._eletronic_document_send()
        for record in self.filtered(filter_nfse_nacional):
            if record.xml_error_message:
                # Skipping in silence leaves the user pressing Send with nothing
                # happening: no state change, no message, no error.
                raise UserError(
                    _(
                        "The XML of %(document)s did not pass schema validation, "
                        "so nothing was sent:\n\n%(errors)s\n\nSet the document "
                        "back to draft and confirm it again to rebuild the XML."
                    )
                    % {
                        "document": record.display_name,
                        "errors": record.xml_error_message,
                    }
                )
            # l10n_br_fiscal_edi calls this hook from _after_document_send,
            # when the state machine already left "a_enviar" for "enviada",
            # so guarding on "a_enviar" would skip every transmission. Only
            # a document that already reached a final state is skipped.
            if record.state_edoc in (
                SITUACAO_EDOC_AUTORIZADA,
                SITUACAO_EDOC_CANCELADA,
            ):
                continue
            record._adn_send_for_authorization()
        return result

    def _adn_send_for_authorization(self):
        self.ensure_one()
        edoc = self.serialize()[0]
        certificate = self.company_id._get_br_certificate()
        signed_xml = edoc.sign_xml(
            edoc.to_xml(),
            certificate.with_context(bin_size=False).content,
            certificate.pkcs12_password,
            edoc.infDPS.Id,
        )
        if not signed_xml.lstrip().startswith("<?xml"):
            signed_xml = '<?xml version="1.0" encoding="UTF-8"?>' + signed_xml
        packed = AdnRestClient.pack_dps(signed_xml)
        response = self._adn_post(lambda client: client.post_dps(packed))
        self._adn_process_response(response, sent_xml=signed_xml)

    def _adn_post(self, call):
        """Run ``call(client)`` against the ADN over mTLS with a temp 0600 PEM."""
        self.ensure_one()
        base_url = ADN_BASE_URL[self.nfse_environment]
        pem = self._adn_mtls_pem()
        tmp = tempfile.NamedTemporaryFile("wb", suffix=".pem", delete=False)
        try:
            os.chmod(tmp.name, 0o600)
            tmp.write(pem)
            tmp.close()
            client = AdnRestClient(base_url, tmp.name)
            try:
                return call(client)
            except RequestException as exc:
                raise UserError(
                    _(
                        "Could not reach the NFS-e Nacional service (ADN) at "
                        "%(url)s: %(err)s"
                    )
                    % {"url": base_url, "err": exc}
                ) from exc
        finally:
            os.unlink(tmp.name)

    def _adn_mtls_pem(self):
        from cryptography.hazmat.primitives.serialization import (
            Encoding,
            NoEncryption,
            PrivateFormat,
            pkcs12,
        )

        certificate = self.company_id._get_br_certificate()
        pfx = base64.b64decode(certificate.with_context(bin_size=False).content)
        password = (certificate.pkcs12_password or "").encode() or None
        key, cert, _extra = pkcs12.load_key_and_certificates(pfx, password)
        pem = key.private_bytes(
            Encoding.PEM, PrivateFormat.TraditionalOpenSSL, NoEncryption()
        )
        pem += cert.public_bytes(Encoding.PEM)
        return pem

    def _adn_process_response(self, response, sent_xml=""):
        self.ensure_one()
        body = response.body or {}
        authorized = response.status_code in (200, 201) and bool(
            body.get("chaveAcesso")
        )
        if authorized:
            nfse_xml = self._adn_decode_nfse(body)
            self.write(
                {
                    "nfse_key": body.get("chaveAcesso"),
                    "nfse_number": body.get("nNFSe")
                    or body.get("numeroNfse")
                    or self._adn_xml_tag(nfse_xml, "nNFSe"),
                    "nfse_protocol": body.get("protocolo")
                    or body.get("nProt")
                    or self._adn_xml_tag(nfse_xml, "nDFSe"),
                    "status_code": str(body.get("status") or "100"),
                    "status_name": body.get("motivo") or _("Authorized"),
                    "edoc_error_message": False,
                }
            )
            self.authorization_event_id.set_done(
                status_code=self.status_code,
                response=self.status_name,
                protocol_date=fields.Datetime.now(),
                protocol_number=self.nfse_protocol,
                file_response_xml=nfse_xml,
            )
            self._change_state(SITUACAO_EDOC_AUTORIZADA)
            self._nfse_mark_replaced(sent_xml, nfse_xml)
        else:
            message = self._adn_format_errors(response)
            self.write(
                {
                    "edoc_error_message": message,
                    "status_code": str(response.status_code),
                    "status_name": _("Rejected"),
                }
            )
            self.authorization_event_id.set_done(
                status_code=str(response.status_code),
                response=message,
                protocol_date=fields.Datetime.now(),
                protocol_number=False,
                file_response_xml=False,
            )
            self.message_post(body=_("NFS-e rejected by the ADN:\n%s") % message)
            self._change_state(SITUACAO_EDOC_REJEITADA)

    @staticmethod
    def _adn_format_errors(response):
        body = response.body or {}
        erros = body.get("erros") or body.get("erro") or []
        lines = []
        for e in erros:
            code = e.get("Codigo") or e.get("codigo")
            desc = e.get("Descricao") or e.get("descricao")
            comp = e.get("complemento") or e.get("Complemento")
            lines.append(f"{code} - {desc}" + (f" ({comp})" if comp else ""))
        if lines:
            return "\n".join(lines)
        return body.get("mensagem") or response.content[:1000].decode(
            "utf-8", "replace"
        )

    @staticmethod
    def _adn_xml_tag(xml, tag):
        if not xml:
            return False
        match = re.search(rf"<{tag}>([^<]+)</{tag}>", xml)
        return match.group(1) if match else False

    @staticmethod
    def _adn_decode_nfse(body):
        raw = body.get("nfseXmlGZipB64")
        if raw:
            return gzip.decompress(base64.b64decode(raw)).decode("utf-8")
        return body.get("nfseXml") or ""

    @api.model
    def _nfse10_clean_cancel_reason(self, justificative):
        """Strip the justification and check it against the xMotivo length.

        The ADN refuses a reason with leading/trailing spaces (E1235), and the
        schema wants 15 to 255 characters, counted after the strip.
        """
        text = (justificative or "").strip()
        if (
            not NFSE_NACIONAL_CANCEL_REASON_MIN
            <= len(text)
            <= NFSE_NACIONAL_CANCEL_REASON_MAX
        ):
            raise UserError(
                _(
                    "The cancellation justification must have between %(min)s "
                    "and %(max)s characters, not counting leading and trailing "
                    "spaces (it has %(size)s).",
                    min=NFSE_NACIONAL_CANCEL_REASON_MIN,
                    max=NFSE_NACIONAL_CANCEL_REASON_MAX,
                    size=len(text),
                )
            )
        return text

    def _nfse10_raise_no_correction(self):
        raise UserError(
            _(
                "The NFS-e Nacional has no correction letter (CC-e): the ADN "
                "does not accept such an event. To fix an issued note, cancel "
                "it and issue a new one."
            )
        )

    def action_document_correction(self):
        if self.filtered(filter_nfse_nacional):
            self._nfse10_raise_no_correction()
        return super().action_document_correction()

    def _document_correction(self, justificative):
        if self.filtered(filter_nfse_nacional):
            # The base implementation only records the text and transmits
            # nothing, which looks like a correction that never happened.
            self._nfse10_raise_no_correction()
        return super()._document_correction(justificative)

    def _document_cancel(self, justificative):
        """Strip and validate the justification of the NFS-e Nacional only.

        The recordset can mix documents: the others (and a note replaced
        through the subst group, for which no event is sent) are untouched.
        """
        result = True
        replaced = self.env.context.get("nfse_replaced_xml")
        # validate everything before anything is sent to the ADN
        reasons = {
            record.id: (
                record._nfse10_clean_cancel_reason(justificative)
                if filter_nfse_nacional(record) and not replaced
                else justificative
            )
            for record in self
        }
        for record in self:
            reason = reasons[record.id]
            if filter_nfse_nacional(record) and not replaced:
                motive = self.env.context.get("nfse_cancel_motive", "1")
                record._adn_cancel(reason, motive)
            result = super(L10nBrFiscalDocument, record)._document_cancel(reason)
        return result

    def _adn_cancel(self, justificative, motive):
        self.ensure_one()
        ped = self._build_cancel_pedreg(justificative, motive)
        certificate = self.company_id._get_br_certificate()
        signed = CommonMixin.sign_xml(
            self._serialize_pedreg(ped),
            certificate.with_context(bin_size=False).content,
            certificate.pkcs12_password,
            ped.infPedReg.Id,
        )
        if not signed.lstrip().startswith("<?xml"):
            signed = '<?xml version="1.0" encoding="UTF-8"?>' + signed
        packed = AdnRestClient.pack_dps(signed)
        response = self._adn_post(
            lambda client: client.post_event(self.nfse_key, packed)
        )
        return self._adn_process_cancel_response(response, signed)

    def _cancel_event_id(self):
        self.ensure_one()
        return f"PRE{self.nfse_key}{NFSE_NACIONAL_CANCEL_EVENT}"

    def _build_cancel_pedreg(self, justificative, motive):
        self.ensure_one()
        cnpj = self.company_id.partner_id.cnpj_cpf_stripped or ""
        dt = (
            pytz.utc.localize(fields.Datetime.now())
            .astimezone(BRAZIL_TZ)
            .isoformat(timespec="seconds")
        )
        inf = TcinfPedReg(
            tpAmb=self.nfse_environment,
            verAplic="Odoo OCA",
            dhEvento=dt,
            CNPJAutor=cnpj,
            chNFSe=self.nfse_key,
            e101101=Te101101(
                xDesc=Te101101XDesc.CANCELAMENTO_DE_NFS_E,
                cMotivo=motive,
                xMotivo=justificative,
            ),
            Id=self._cancel_event_id(),
        )
        return PedRegEvento(infPedReg=inf, versao="1.00")

    @staticmethod
    def _serialize_pedreg(ped):
        from xsdata.formats.dataclass.serializers import XmlSerializer
        from xsdata.formats.dataclass.serializers.config import SerializerConfig

        serializer = XmlSerializer(config=SerializerConfig(pretty_print=False))
        return serializer.render(
            ped, ns_map={None: "http://www.sped.fazenda.gov.br/nfse"}
        )

    def _adn_process_cancel_response(self, response, signed_xml):
        self.ensure_one()
        if response.status_code not in (200, 201):
            raise UserError(
                _("NFS-e cancellation rejected by the ADN:\n%s")
                % self._adn_format_errors(response)
            )
        body = response.body or {}
        event = self.event_ids.create_event_save_xml(
            company_id=self.company_id,
            environment=self._nfse_nacional_event_env(),
            event_type="2",
            xml_file=signed_xml,
            document_id=self,
        )
        self.cancel_event_id = event
        event.set_done(
            status_code=str(response.status_code),
            response=body.get("mensagem") or _("Cancelled"),
            protocol_date=fields.Datetime.now(),
            protocol_number=body.get("protocolo") or body.get("nProt") or False,
            file_response_xml=self._adn_decode_nfse(body) or signed_xml,
        )
        return True

    def action_adn_check_status(self):
        for record in self.filtered(filter_nfse_nacional):
            record._adn_check_cancellation_status()

    def _adn_check_cancellation_status(self):
        self.ensure_one()
        if self.state_edoc != SITUACAO_EDOC_AUTORIZADA:
            return
        for event_type in (
            NFSE_NACIONAL_CANCEL_EVENT,
            NFSE_NACIONAL_CANCEL_OFICIO_EVENT,
        ):
            response = self._adn_post(
                lambda client, et=event_type: client.get_event(self.nfse_key, et, "1")
            )
            if response.status_code in (200, 201):
                self._adn_register_external_cancellation(event_type, response)
                return

    def _adn_register_external_cancellation(self, event_type, response):
        self.ensure_one()
        body = response.body or {}
        raw = body.get("eventoXmlGZipB64")
        xml = gzip.decompress(base64.b64decode(raw)).decode("utf-8") if raw else ""
        event = self.event_ids.create_event_save_xml(
            company_id=self.company_id,
            environment=self._nfse_nacional_event_env(),
            event_type="2",
            xml_file=xml,
            document_id=self,
        )
        self.cancel_event_id = event
        event.set_done(
            status_code=event_type,
            response=_("Cancelled at the ADN by another means (event %s)") % event_type,
            protocol_date=fields.Datetime.now(),
            protocol_number=False,
            file_response_xml=xml,
        )
        self.message_post(
            body=_(
                "NFS-e was cancelled directly at the ADN (event %s), "
                "detected via status check."
            )
            % event_type
        )
        self._change_state(SITUACAO_EDOC_CANCELADA)

    def make_pdf(self):
        nacional_docs = self.filtered(filter_nfse_nacional)
        if not nacional_docs:
            return super().make_pdf()
        report = self.env["ir.actions.report"]
        for record in nacional_docs:
            pdf = report._render_qweb_pdf(DANFSE_NACIONAL_TEMPLATE, record.ids)[0]
            vals = {
                "name": f"DANFSe-{record.document_number or record.id}.pdf",
                "res_model": record._name,
                "res_id": record.id,
                "datas": base64.b64encode(pdf),
                "mimetype": "application/pdf",
                "type": "binary",
            }
            if record.file_report_id:
                record.file_report_id.write(vals)
            else:
                record.file_report_id = self.env["ir.attachment"].create(vals)
        remaining = self - nacional_docs
        if remaining:
            return super(L10nBrFiscalDocument, remaining).make_pdf()
