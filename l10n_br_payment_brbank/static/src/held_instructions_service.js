/** @odoo-module */
import {registry} from "@web/core/registry";

export const heldInstructionsService = {
    dependencies: ["bus_service", "action"],
    start(env, {bus_service, action}) {
        bus_service.subscribe(
            "l10n_br_payment_brbank.instructions_held",
            ({instruction_ids}) => {
                action.doAction({
                    type: "ir.actions.act_window",
                    res_model: "l10n_br.boleto.instruction.review",
                    views: [[false, "form"]],
                    target: "new",
                    context: {default_instruction_ids: instruction_ids},
                });
            }
        );
        bus_service.start();
    },
};
registry
    .category("services")
    .add("l10n_br_payment_brbank.held_instructions", heldInstructionsService);
