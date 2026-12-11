# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

from collections import deque

from odoo.tests import TransactionCase, tagged
from odoo.tools import sql

IBS_MUN_FIELDS = ("ibs_mun_percent", "ibs_mun_value")
SENTINEL = 987654.32


@tagged("post_install", "-at_install")
class TestIbsSplitNoRecompute(TransactionCase):
    """Updating a database created before the IBS municipal split must not
    recompute the existing lines: the two new stored fields share the compute
    method of ~100 tax fields, so a schema update that schedules them for
    computation rewrites the whole history (including the value of documents
    already authorized by the SEFAZ). The columns are created with zero
    instead, which is what the split gives to any line without a municipal
    part."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, tracking_disable=True))
        cls.models = [
            cls.env[name]
            for name, klass in cls.env.registry.items()
            if klass._auto
            and not klass._abstract
            and all(
                f in klass._fields and klass._fields[f].store for f in IBS_MUN_FIELDS
            )
            and sql.table_exists(cls.env.cr, klass._table)
        ]

    def _update_schema(self, model):
        """What ``-u`` does to the table of the model (``_auto_init``)."""
        model.invalidate_model()
        registry = self.env.registry
        registry._post_init_queue = deque()
        try:
            model._auto_init()
        finally:
            del registry._post_init_queue

    def _legacy_schema(self, model):
        """Table as it was before the split: no ibs_mun_* columns."""
        for name in IBS_MUN_FIELDS:
            self.env.cr.execute(
                f'ALTER TABLE "{model._table}" DROP COLUMN IF EXISTS "{name}"'
            )

    def test_models_inheriting_the_mixin_were_found(self):
        self.assertIn(
            "l10n_br_fiscal.document.line", [model._name for model in self.models]
        )

    def test_schema_update_does_not_schedule_a_recompute(self):
        for model in self.models:
            with self.subTest(model=model._name):
                self._legacy_schema(model)
                self._update_schema(model)
                scheduled = {
                    field.name
                    for field in self.env.fields_to_compute()
                    if field.model_name == model._name
                }
                self.assertFalse(
                    scheduled & set(IBS_MUN_FIELDS),
                    "the update would recompute the existing lines",
                )

    def test_existing_rows_get_zero_and_keep_their_values(self):
        line = self.env["l10n_br_fiscal.document.line"].search([], limit=1)
        self.assertTrue(line, "no fiscal document line to rewrite")
        model = line
        self._legacy_schema(model)
        self.env.cr.execute(
            f'UPDATE "{model._table}" SET cofins_value = %s WHERE id = %s',
            (SENTINEL, line.id),
        )
        self._update_schema(model)
        self.env.flush_all()
        self.env.cr.execute(
            f'SELECT cofins_value, ibs_mun_percent, ibs_mun_value FROM "{model._table}"'
            " WHERE id = %s",
            (line.id,),
        )
        cofins, mun_percent, mun_value = self.env.cr.fetchone()
        self.assertEqual(cofins, SENTINEL, "an existing line was recomputed")
        self.assertEqual(mun_percent, 0.0)
        self.assertEqual(mun_value, 0.0)
        self.env.cr.execute(
            f'SELECT count(*) FROM "{model._table}" WHERE ibs_mun_percent IS NULL'
            " OR ibs_mun_value IS NULL"
        )
        self.assertEqual(self.env.cr.fetchone()[0], 0)

    def test_columns_have_the_type_of_the_fields(self):
        for model in self.models:
            with self.subTest(model=model._name):
                self._legacy_schema(model)
                self._update_schema(model)
                columns = sql.table_columns(self.env.cr, model._table)
                for name in IBS_MUN_FIELDS:
                    expected = model._fields[name].column_type[0]
                    self.assertEqual(columns[name]["udt_name"], expected)
