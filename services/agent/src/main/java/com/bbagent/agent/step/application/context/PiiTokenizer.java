package com.bbagent.agent.step.application.context;

import com.bbagent.agent.step.application.port.LlmInvalidResponseException;
import com.bbagent.agent.step.contract.ActionArguments;
import com.bbagent.agent.step.contract.AnswerArguments;
import com.bbagent.agent.step.contract.BankReadArguments;
import com.bbagent.agent.step.contract.BankReadFilters;
import com.bbagent.agent.step.contract.CancelDraftArguments;
import com.bbagent.agent.step.contract.ClarifyArguments;
import com.bbagent.agent.step.contract.DraftArguments;
import com.bbagent.agent.step.contract.SearchRulesArguments;
import com.bbagent.agent.step.contract.StepResponse;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.node.ArrayNode;
import tools.jackson.databind.node.JsonNodeFactory;
import tools.jackson.databind.node.ObjectNode;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Per-step PII tokenizer and detokenizer.
 * Replaces sensitive banking PII with typed placeholders before prompts leave the service boundary
 * and restores original values only after {@code StepDecisionValidator} validates the decision.
 */
public final class PiiTokenizer {

    private static final Pattern IBAN_PATTERN = Pattern.compile(
            "(?i)\\b[A-Z]{2}\\d{2}[A-Z0-9]{10,30}\\b");
    private static final Pattern BY_PRINT_IBAN_PATTERN = Pattern.compile(
            "(?i)\\bBY\\d{2}\\h+[A-Z0-9]{4}\\h+\\d{4}(?:\\h+[A-Z0-9]{4}){4}\\b");
    private static final Pattern PAN_PATTERN = Pattern.compile(
            "\\b(?:[2-6]\\d{3}[ -]?\\d{4}[ -]?\\d{4}[ -]?\\d{4}|\\d{4}[ -]\\d{4}[ -]\\d{4}[ -]\\d{4})\\b");
    private static final Pattern EMAIL_PATTERN = Pattern.compile(
            "\\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}\\b");
    private static final Pattern PHONE_PATTERN = Pattern.compile(
            "(?<!\\d)(?:\\+375|\\+7|80)(?:[\\s()-]?\\d){7,11}(?!\\d)");
    private static final Pattern UNP_TEXT_PATTERN = Pattern.compile(
            "(?iuU)\\b(УНП|UNP)(\\s*[:№#]?\\s*)([A-ZА-ЯЁ0-9]{2}\\d{7}|\\d{3}(?:[\\h-]+\\d{3}){2})\\b");
    private static final Pattern BIC_TEXT_PATTERN = Pattern.compile(
            "(?iu)(БИК|BIC)(\\s*[:№#]?\\s*)([A-Z]{4}[A-Z]{2}[A-Z0-9]{2}(?:[A-Z0-9]{3})?)\\b");
    private static final Pattern BY_BIC_PATTERN = Pattern.compile(
            "(?i)\\b[A-Z]{4}BY[A-Z0-9]{2}(?:[A-Z0-9]{3})?\\b");
    private static final Pattern BY_PERSONAL_ID_PATTERN = Pattern.compile(
            "(?iu)\\b\\d{7}[A-ZА-ЯЁ]\\d{3}[A-ZА-ЯЁ]{2}\\d\\b");
    private static final Pattern PASSPORT_TEXT_PATTERN = Pattern.compile(
            "(?iuU)\\b(паспорт(?:а)?|passport)(\\h*[:№#]?\\h*)([A-ZА-ЯЁ]{2}\\h*\\d{7})\\b");
    private static final Pattern QUOTED_COMPANY_PATTERN = Pattern.compile(
            "(?iuU)\\b(?:ООО|ОАО|ЗАО|ОДО|ЧУП|УП)\\h*[«\"][^»\"\\r\\n]{1,120}[»\"]");
    private static final Pattern TOKEN_PATTERN = Pattern.compile(
            "(?i)<(?:IBAN|UNP|BIC|PHONE|EMAIL|PAN|CP_NAME|PERSONAL_ID|PASSPORT|ADDRESS)_[A-Z0-9]+>");
    private static final Pattern CAMEL_BOUNDARY = Pattern.compile("([a-z0-9])([A-Z])");
    private static final String MASKED = "[скрыто]";

    private static final Set<String> PROTOCOL_REFERENCES = Set.of(
            "id", "counterparty_id", "document_id", "payment_id", "draft_id", "transaction_id",
            "command_id", "step_id", "run_id", "trace_id", "forecast_id", "candidate_ids",
            "source_document_id", "rule_id", "rule_version");
    private static final Set<String> IBAN_FIELDS = Set.of(
            "iban", "payer_iban", "recipient_iban", "account_number");
    private static final Set<String> UNP_FIELDS = Set.of(
            "unp", "payer_unp", "recipient_unp", "tax_id");
    private static final Set<String> BIC_FIELDS = Set.of(
            "bic", "bik", "payer_bic", "recipient_bic");
    private static final Set<String> PHONE_FIELDS = Set.of(
            "phone", "phone_number", "mobile");
    private static final Set<String> EMAIL_FIELDS = Set.of(
            "email", "e_mail");
    private static final Set<String> PAN_FIELDS = Set.of(
            "pan", "card_number", "card_pan");
    private static final Set<String> CP_NAME_FIELDS = Set.of(
            "counterparty", "counterparty_name", "recipient", "recipient_name", "payer",
            "payer_name", "client_name", "full_name", "legal_name");
    private static final Set<String> PERSONAL_ID_FIELDS = Set.of(
            "personal_id", "personal_number", "identification_number", "national_id");
    private static final Set<String> PASSPORT_FIELDS = Set.of("passport", "passport_number");
    private static final Set<String> ADDRESS_FIELDS = Set.of(
            "address", "postal_address", "registered_address", "legal_address");
    private final SecretScrubber secretScrubber = new SecretScrubber();

    public TokenMap newTokenMap() {
        return new TokenMap();
    }

    public String tokenizeText(String text, TokenMap map) {
        if (text == null || text.isEmpty()) {
            return text;
        }
        String result = TOKEN_PATTERN.matcher(text).replaceAll("[REFERENCE]");
        result = replaceKnownNames(result, map);
        result = replacePattern(result, QUOTED_COMPANY_PATTERN, "CP_NAME", map);
        return tokenizeIdentifiers(result, map);
    }

    private String tokenizeIdentifiers(String text, TokenMap map) {
        String result = tokenizeIbans(text, map);
        result = replacePattern(result, BY_PERSONAL_ID_PATTERN, "PERSONAL_ID", map);
        result = replaceGroupPattern(result, PASSPORT_TEXT_PATTERN, "PASSPORT", map);
        result = replacePattern(result, PAN_PATTERN, "PAN", map);
        result = replacePattern(result, EMAIL_PATTERN, "EMAIL", map);
        result = replacePattern(result, PHONE_PATTERN, "PHONE", map);
        result = replaceGroupPattern(result, UNP_TEXT_PATTERN, "UNP", map);
        result = replaceGroupPattern(result, BIC_TEXT_PATTERN, "BIC", map);
        return replacePattern(result, BY_BIC_PATTERN, "BIC", map);
    }

    public JsonNode tokenizeNode(JsonNode node, TokenMap map) {
        return tokenizeNode(node, map, null, false);
    }

    private JsonNode tokenizeNode(JsonNode node, TokenMap map, String fieldName, boolean insideCandidates) {
        if (node == null || node.isNull()) {
            return node;
        }
        if (node.isObject()) {
            ObjectNode copy = JsonNodeFactory.instance.objectNode();
            node.properties().forEach(entry -> {
                String key = entry.getKey();
                boolean childInCandidates = insideCandidates || "candidates".equals(key);
                copy.set(key, tokenizeNode(entry.getValue(), map, key, childInCandidates));
            });
            return copy;
        }
        if (node.isArray()) {
            ArrayNode copy = JsonNodeFactory.instance.arrayNode(node.size());
            for (JsonNode element : node) {
                copy.add(tokenizeNode(element, map, fieldName, insideCandidates));
            }
            return copy;
        }
        if (node.isString() || node.isNumber()) {
            String value = TOKEN_PATTERN.matcher(node.asString()).replaceAll("[REFERENCE]");
            String normalizedField = fieldName == null ? "" : CAMEL_BOUNDARY.matcher(fieldName)
                    .replaceAll("$1_$2").replace('-', '_').toLowerCase(Locale.ROOT);
            if (PROTOCOL_REFERENCES.contains(normalizedField)) {
                return node.isString()
                        ? JsonNodeFactory.instance.stringNode(tokenizeIbans(value, map))
                        : node;
            }
            if (!value.isBlank()) {
                if (IBAN_FIELDS.contains(normalizedField)) {
                    return JsonNodeFactory.instance.stringNode(map.register("IBAN", value));
                }
                if (UNP_FIELDS.contains(normalizedField)) {
                    return JsonNodeFactory.instance.stringNode(map.register("UNP", value));
                }
                if (BIC_FIELDS.contains(normalizedField)) {
                    return JsonNodeFactory.instance.stringNode(map.register("BIC", value));
                }
                if (PHONE_FIELDS.contains(normalizedField)) {
                    return JsonNodeFactory.instance.stringNode(map.register("PHONE", value));
                }
                if (EMAIL_FIELDS.contains(normalizedField)) {
                    return JsonNodeFactory.instance.stringNode(map.register("EMAIL", value));
                }
                if (PAN_FIELDS.contains(normalizedField)) {
                    return JsonNodeFactory.instance.stringNode(map.register("PAN", value));
                }
                if (CP_NAME_FIELDS.contains(normalizedField)
                        || (insideCandidates && "name".equals(normalizedField))) {
                    return JsonNodeFactory.instance.stringNode(map.register("CP_NAME", value));
                }
                if (PERSONAL_ID_FIELDS.contains(normalizedField)) {
                    return JsonNodeFactory.instance.stringNode(map.register("PERSONAL_ID", value));
                }
                if (PASSPORT_FIELDS.contains(normalizedField)) {
                    return JsonNodeFactory.instance.stringNode(map.register("PASSPORT", value));
                }
                if (ADDRESS_FIELDS.contains(normalizedField)) {
                    return JsonNodeFactory.instance.stringNode(map.register("ADDRESS", value));
                }
            }
            if (node.isString()) {
                return JsonNodeFactory.instance.stringNode(tokenizeText(value, map));
            }
        }
        return node;
    }

    public StepResponse detokenize(StepResponse decision, TokenMap map) {
        if (decision == null) {
            return decision;
        }
        ActionArguments updatedArgs = switch (decision.getArguments()) {
            case AnswerArguments ans -> AnswerArguments.builder()
                    .text(renderText(ans.getText(), map))
                    .sources(ans.getSources().stream().map(id -> restoreReference(id, map)).toList())
                    .assumptions(renderList(ans.getAssumptions(), map))
                    .nextStep(renderText(ans.getNextStep(), map))
                    .build();
            case ClarifyArguments clar -> ClarifyArguments.builder()
                    .question(renderText(clar.getQuestion(), map))
                    .candidateIds(clar.getCandidateIds() == null ? null
                            : clar.getCandidateIds().stream().map(this::rejectAliases).toList())
                    .options(renderList(clar.getOptions(), map))
                    .build();
            case DraftArguments draft -> DraftArguments.builder()
                    .accountId(restoreReference(draft.getAccountId(), map))
                    .counterpartyId(rejectAliases(draft.getCounterpartyId()))
                    .amount(draft.getAmount())
                    .currency(draft.getCurrency())
                    .purpose(restoreActionText(draft.getPurpose(), map))
                    .executionDate(draft.getExecutionDate())
                    .sourceDocumentId(rejectAliases(draft.getSourceDocumentId()))
                    .minBalance(draft.getMinBalance())
                    .build();
            case SearchRulesArguments rules -> SearchRulesArguments.builder()
                    .query(restoreActionText(rules.getQuery(), map))
                    .ruleId(rejectAliases(rules.getRuleId()))
                    .ruleVersion(rejectAliases(rules.getRuleVersion()))
                    .build();
            case BankReadArguments read -> {
                BankReadFilters filters = read.getFilters();
                BankReadFilters updatedFilters = BankReadFilters.builder()
                        .accountId(restoreReference(filters.getAccountId(), map))
                        .counterpartyId(rejectAliases(filters.getCounterpartyId()))
                        .paymentId(rejectAliases(filters.getPaymentId()))
                        .query(restoreActionText(filters.getQuery(), map))
                        .currency(filters.getCurrency())
                        .targetDate(filters.getTargetDate())
                        .horizonDays(filters.getHorizonDays())
                        .dateFrom(filters.getDateFrom())
                        .dateTo(filters.getDateTo())
                        .direction(filters.getDirection())
                        .minAmount(filters.getMinAmount())
                        .maxAmount(filters.getMaxAmount())
                        .paymentAmount(filters.getPaymentAmount())
                        .limit(filters.getLimit())
                        .cursor(rejectAliases(filters.getCursor()))
                        .build();
                yield BankReadArguments.builder()
                        .operation(read.getOperation())
                        .filters(updatedFilters)
                        .build();
            }
            case CancelDraftArguments cancel -> CancelDraftArguments.builder()
                    .draftId(rejectAliases(cancel.getDraftId()))
                    .reason(renderText(cancel.getReason(), map))
                    .build();
            default -> decision.getArguments();
        };
        return StepResponse.builder()
                .stepId(decision.getStepId())
                .action(decision.getAction())
                .arguments(updatedArgs)
                .evidence(decision.getEvidence())
                .build();
    }

    private String restoreActionText(String text, TokenMap map) {
        if (text == null) {
            return text;
        }
        String withoutAliases = TOKEN_PATTERN.matcher(text).replaceAll("");
        if (!withoutAliases.equals(tokenizeText(withoutAliases, newTokenMap()))
                || !withoutAliases.equals(secretScrubber.scrubText(withoutAliases))
                || text.contains("[EXCLUDED]") || text.contains("[REFERENCE]")) {
            throw invalidReference();
        }
        return TOKEN_PATTERN.matcher(text).replaceAll(match -> {
            String token = match.group();
            if (!token.startsWith("<IBAN_") && !token.startsWith("<UNP_")
                    && !token.startsWith("<BIC_") && !token.startsWith("<CP_NAME_")) {
                throw invalidReference();
            }
            return Matcher.quoteReplacement(requireAlias(token, map));
        });
    }

    private String requireAlias(String token, TokenMap map) {
        String original = map.resolve(token);
        if (original == null || original.contains("[REFERENCE]") || original.contains("[EXCLUDED]")) {
            throw invalidReference();
        }
        return original;
    }

    private String restoreReference(String id, TokenMap map) {
        if (id == null || !TOKEN_PATTERN.matcher(id).find()) {
            if (id != null && (IBAN_PATTERN.matcher(id).find() || BY_PRINT_IBAN_PATTERN.matcher(id).find())) {
                throw invalidReference();
            }
            return rejectAliases(id);
        }
        if (!id.startsWith("<IBAN_") || !TOKEN_PATTERN.matcher(id).matches()) {
            throw invalidReference();
        }
        return requireAlias(id, map);
    }

    private String rejectAliases(String id) {
        if (id != null && (TOKEN_PATTERN.matcher(id).find() || id.contains("[REFERENCE]"))) {
            throw invalidReference();
        }
        return id;
    }

    private static LlmInvalidResponseException invalidReference() {
        return new LlmInvalidResponseException("Invalid model privacy reference", "arguments", "invalid_privacy_reference");
    }

    private String renderText(String text, TokenMap map) {
        if (text == null) {
            return null;
        }
        String scrubbed = secretScrubber.scrubText(text);
        String masked = maskUnaliasedText(scrubbed);
        return TOKEN_PATTERN.matcher(masked).replaceAll(match -> {
            String token = match.group();
            String name = token.startsWith("<CP_NAME_") ? map.resolve(token) : null;
            return Matcher.quoteReplacement(name == null ? MASKED : maskLiteralIdentifiers(secretScrubber.scrubText(name)));
        });
    }

    private String maskUnaliasedText(String text) {
        // Keep model references separate from identifiers supplied literally by the model.
        Matcher aliases = TOKEN_PATTERN.matcher(text);
        StringBuilder result = new StringBuilder();
        int start = 0;
        while (aliases.find()) {
            result.append(maskLiteralIdentifiers(text.substring(start, aliases.start()))).append(aliases.group());
            start = aliases.end();
        }
        return result.append(maskLiteralIdentifiers(text.substring(start))).toString();
    }

    private String maskLiteralIdentifiers(String text) {
        return TOKEN_PATTERN.matcher(tokenizeIdentifiers(text, newTokenMap())).replaceAll(MASKED);
    }

    private List<String> renderList(List<String> items, TokenMap map) {
        if (items == null) {
            return null;
        }
        List<String> out = new ArrayList<>(items.size());
        for (String item : items) {
            out.add(renderText(item, map));
        }
        return out;
    }

    private String replaceKnownNames(String text, TokenMap map) {
        String result = text;
        for (Map.Entry<String, String> entry : map.names.entrySet()) {
            Pattern name = Pattern.compile("(?iu)(?<![\\p{L}\\p{N}])" + Pattern.quote(entry.getKey())
                    + "(?![\\p{L}\\p{N}])");
            result = name.matcher(result).replaceAll(entry.getValue());
        }
        return result;
    }

    private String tokenizeIbans(String text, TokenMap map) {
        String withPrintAliases = replacePattern(text, BY_PRINT_IBAN_PATTERN, "IBAN", map);
        return replacePattern(withPrintAliases, IBAN_PATTERN, "IBAN", map);
    }

    private String replacePattern(String text, Pattern pattern, String prefix, TokenMap map) {
        Matcher matcher = pattern.matcher(text);
        StringBuilder sb = new StringBuilder();
        while (matcher.find()) {
            String token = map.register(prefix, matcher.group());
            matcher.appendReplacement(sb, Matcher.quoteReplacement(token));
        }
        matcher.appendTail(sb);
        return sb.toString();
    }

    private String replaceGroupPattern(String text, Pattern pattern, String prefix, TokenMap map) {
        Matcher matcher = pattern.matcher(text);
        StringBuilder sb = new StringBuilder();
        while (matcher.find()) {
            String label = matcher.group(1);
            String sep = matcher.group(2);
            String value = matcher.group(3);
            String token = map.register(prefix, value);
            matcher.appendReplacement(sb, Matcher.quoteReplacement(label + sep + token));
        }
        matcher.appendTail(sb);
        return sb.toString();
    }

    public static final class TokenMap {

        private final Map<String, Integer> counters = new HashMap<>();
        private final Map<String, String> valueToToken = new LinkedHashMap<>();
        private final Map<String, String> tokenToValue = new LinkedHashMap<>();
        private final Map<String, String> names = new LinkedHashMap<>();

        String register(String prefix, String rawValue) {
            String key = prefix + ":" + rawValue;
            String existing = valueToToken.get(key);
            if (existing != null) {
                return existing;
            }
            int next = counters.merge(prefix, 1, Integer::sum);
            String token = "<" + prefix + "_" + next + ">";
            valueToToken.put(key, token);
            tokenToValue.put(token, rawValue);
            if ("CP_NAME".equals(prefix)) {
                names.put(rawValue, token);
            }
            return token;
        }

        public String resolve(String token) {
            return tokenToValue.get(token);
        }

        public boolean isEmpty() {
            return tokenToValue.isEmpty();
        }

        public int size() {
            return tokenToValue.size();
        }
    }
}
