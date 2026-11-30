# Copyright 2026 KMEE
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).

{
    "name": "Brazilian Localization Purchase Deposit EDI",
    "summary": "Deduct the vendor deposits from the bills of imported documents",
    "category": "Localisation",
    "version": "18.0.1.0.0",
    "license": "AGPL-3",
    "author": "KMEE, Odoo Community Association (OCA)",
    "maintainers": ["mileo"],
    "website": "https://github.com/OCA/l10n-brazil",
    "development_status": "Beta",
    "depends": [
        "l10n_br_purchase_deposit",
        "l10n_br_purchase_edi",
    ],
    "installable": True,
    "auto_install": True,
}
