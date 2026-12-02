package com.bbagent.agent.step.adapter.llm.live;

import com.bbagent.agent.step.application.port.LlmPromptMetadata;
import com.bbagent.agent.step.application.port.LlmUnavailableException;
import com.bbagent.agent.step.contract.ActionType;
import com.bbagent.agent.step.contract.BankReadOperation;

import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

final class StepResponseSchema {

    private static final Map<String, String> STRING = Map.of("type", "string");
    private static final Map<String, String> INTEGER = Map.of("type", "integer");
    private static final Map<String, Object> STRINGS = Map.of("type", "array", "items", STRING);

    private StepResponseSchema() {
    }

    static OpenAiChatProtocol.JsonSchema forPrompt(LlmPromptMetadata metadata) {
        if (metadata.stepId() == null || metadata.allowedActions().isEmpty()) {
            throw new LlmUnavailableException("A step id and allowed actions are required for structured output");
        }
        List<Map<String, Object>> decisions = metadata.allowedActions().stream()
                .map(action -> ActionType.findByValue(action).orElseThrow())
                .map(action -> decision(metadata.stepId(), action))
                .toList();
        return new OpenAiChatProtocol.JsonSchema("step_decision", Map.of("type", "object", "anyOf", decisions));
    }

    static OpenAiChatProtocol.JsonSchema verification(LlmPromptMetadata metadata) {
        String version = metadata.attributes().get("candidate_version");
        if (metadata.stepId() == null || version == null) {
            throw new LlmUnavailableException("A bound candidate version is required for verification");
        }
        Map<String, Object> reason = object(Map.of("claim_id", Map.of("const", "c1"),
                "code", Map.of("enum", List.of("unsupported_claim", "contradiction", "missing_source",
                        "unsafe_instruction"))), List.of("claim_id", "code"));
        return new OpenAiChatProtocol.JsonSchema("candidate_verdict", object(Map.of(
                "step_id", Map.of("type", "string", "const", metadata.stepId()),
                "candidate_version", Map.of("type", "string", "const", version),
                "verdict", Map.of("enum", List.of("approve", "clarify", "reject")),
                "reasons", Map.of("type", "array", "items", reason)),
                List.of("step_id", "candidate_version", "verdict", "reasons")), true);
    }

    private static Map<String, Object> decision(String stepId, ActionType action) {
        Map<String, Object> properties = new LinkedHashMap<>();
        properties.put("step_id", Map.of("const", stepId));
        properties.put("action", Map.of("const", action.getValue()));
        properties.put("arguments", arguments(action));
        properties.put("evidence", STRINGS);
        return object(properties, List.copyOf(properties.keySet()));
    }

    private static Map<String, Object> arguments(ActionType action) {
        return switch (action) {
            case BANK_READ -> object(Map.of(
                    "operation", Map.of("enum", Arrays.stream(BankReadOperation.values())
                            .map(BankReadOperation::getValue).toList()),
                    "filters", readFilters()), List.of("operation", "filters"));
            case DRAFT -> object(strings("account_id", "counterparty_id", "amount", "currency",
                            "purpose", "execution_date", "source_document_id", "min_balance"),
                    List.of("account_id", "counterparty_id", "amount", "currency", "purpose"));
            case SEARCH_RULES -> object(strings("query", "rule_id", "rule_version"), List.of("query"));
            case CLARIFY -> object(Map.of("question", STRING, "candidate_ids", STRINGS, "options", STRINGS),
                    List.of("question"));
            case ANSWER -> object(Map.of("text", STRING, "sources", STRINGS, "assumptions", STRINGS,
                    "next_step", STRING), List.of("text", "sources"));
            case CANCEL_DRAFT -> object(strings("draft_id", "reason"), List.of("draft_id"));
        };
    }

    private static Map<String, Object> readFilters() {
        Map<String, Object> filters = strings("account_id", "counterparty_id", "payment_id", "query",
                "currency", "target_date", "date_from", "date_to", "direction", "min_amount",
                "max_amount", "payment_amount", "cursor");
        filters.put("horizon_days", INTEGER);
        filters.put("limit", INTEGER);
        return object(filters, List.of());
    }

    private static Map<String, Object> strings(String... fields) {
        Map<String, Object> properties = new LinkedHashMap<>();
        for (String field : fields) {
            properties.put(field, STRING);
        }
        return properties;
    }

    private static Map<String, Object> object(Map<String, Object> fields, List<String> required) {
        return Map.of("type", "object", "properties", fields, "required", required,
                "additionalProperties", false);
    }
}
