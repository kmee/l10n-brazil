# Copyright 2026 KMEE
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from odoo import fields, models

from ..models.document import NFSE_GISS_CANCEL_CODES


class DocumentCancelWizard(models.TransientModel):
    _inherit = "l10n_br_fiscal.document.cancel.wizard"

    is_nfse_giss = fields.Boolean(related="document_id.is_nfse_giss")
    nfse_giss_cancel_code = fields.Selection(
        selection=NFSE_GISS_CANCEL_CODES,
        string="Cancellation Reason (GissOnline)",
    )

    def do_cancel(self):
        # the reason goes with the document: the cancellation reads it there,
        # and it stays on the cancelled NFS-e
        if self.document_id.is_nfse_giss:
            self.document_id.nfse_giss_cancel_code = self.nfse_giss_cancel_code
        return super().do_cancel()
