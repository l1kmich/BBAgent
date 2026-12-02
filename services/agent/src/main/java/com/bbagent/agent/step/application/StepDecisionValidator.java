package com.bbagent.agent.step.application;

import com.bbagent.agent.step.contract.AnswerArguments;
import com.bbagent.agent.step.contract.BankReadArguments;
import com.bbagent.agent.step.contract.BankReadOperation;
import com.bbagent.agent.step.contract.HistoryItem;
import com.bbagent.agent.step.contract.Candidate;
import com.bbagent.agent.step.contract.ClarifyArguments;
import com.bbagent.agent.step.contract.DraftArguments;
import com.bbagent.agent.step.contract.Observation;
import com.bbagent.agent.step.contract.SearchRulesArguments;
import com.bbagent.agent.step.contract.StepRequest;
import com.bbagent.agent.step.contract.StepResponse;
import com.bbagent.agent.step.application.port.LlmInvalidResponseException;
import com.bbagent.agent.step.application.port.LlmRawOutput;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.DeserializationFeature;
import tools.jackson.databind.ObjectMapper;
import tools.jackson.databind.ObjectReader;
import jakarta.validation.Validator;

import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.function.UnaryOperator;

public final class StepDecisionValidator {

    private final ObjectMapper mapper;
    private final ObjectReader responseReader;
    private final Validator validator;

    public StepDecisionValidator(ObjectMapper mapper, Validator validator) {
        this.mapper = mapper;
        this.responseReader = mapper.readerFor(StepResponse.class).with(
                DeserializationFeature.FAIL_ON_TRAILING_TOKENS,
                DeserializationFeature.FAIL_ON_READING_DUP_TREE_KEY);
        this.validator = validator;
    }

    StepResponse validate(StepRequest request, LlmRawOutput output) {
        return validate(request, output, UnaryOperator.identity());
    }

    StepResponse validate(StepRequest request, LlmRawOutput output, UnaryOperator<StepResponse> restore) {
        StepResponse decision;
        try {
            decision = responseReader.readValue(output.content());
        } catch (JacksonException ex) {
            throw invalid("response", "invalid_decision_json");
        }
        require(decision != null && validator.validate(decision).isEmpty(), "response", "invalid_decision_fields");
        require(request.getStepId().equals(decision.getStepId()), "step_id", "step_id_mismatch");
        require(request.isActionAllowed(decision.getAction()), "action", "disallowed_action");
        require(request.observationIds().containsAll(decision.getEvidence()), "evidence", "unknown_evidence_id");
        StepResponse resolved = restore.apply(decision);
        require(resolved == decision || validator.validate(resolved).isEmpty(), "response", "invalid_decision_fields");

        return validateDecision(request, resolved);
    }

    StepResponse validateDecision(StepRequest request, StepResponse resolved) {
        require(validator.validate(resolved).isEmpty(), "response", "invalid_decision_fields");
        require(request.getStepId().equals(resolved.getStepId()), "step_id", "step_id_mismatch");
        require(request.isActionAllowed(resolved.getAction()), "action", "disallowed_action");
        require(request.observationIds().containsAll(resolved.getEvidence()), "evidence", "unknown_evidence_id");
        List<Observation> observations = request.getObservations();
        switch (resolved.getArguments()) {
            case BankReadArguments arguments -> validateRead(arguments, observations);
            case ClarifyArguments arguments -> validateCandidates(arguments, observations, resolved.getEvidence());
            case DraftArguments arguments -> validateDraft(arguments, observations);
            case SearchRulesArguments arguments -> validateRule(arguments, observations);
            case AnswerArguments arguments -> validateSources(arguments, observations);
            default -> { }
        }
        return resolved;
    }

    BankReadArguments previousTransactionSearch(StepRequest request) {
        boolean currentTurn = true;
        for (HistoryItem item : request.getHistory().reversed()) {
            if ("user".equals(item.getRole())) {
                if (!currentTurn) {
                    break;
                }
                currentTurn = false;
                continue;
            }
            if (!currentTurn && "step".equals(item.getRole()) && "bank_read".equals(item.getAction())
                    && item.getArguments() != null
                    && "get_transactions".equals(item.getArguments().get("operation"))) {
                try {
                    BankReadArguments previous = mapper.convertValue(item.getArguments(), BankReadArguments.class);
                    if (validator.validate(previous).isEmpty() && previous.getFilters().getPaymentId() == null) {
                        return previous;
                    }
                } catch (IllegalArgumentException ex) {
                    // Older or incompatible history cannot be used to reconstruct a bank request.
                }
                break;
            }
        }
        return null;
    }

    private void validateRead(BankReadArguments arguments, List<Observation> observations) {
        Set<String> accountIds = new HashSet<>();
        Set<String> paymentIds = new HashSet<>();
        for (Observation observation : observations) {
            addString(accountIds, observation.getBalance(), "account_id");
            addString(accountIds, observation.getForecast(), "account_id");
            addString(accountIds, observation.getAdditionalFields(), "account_id");
            if (observation.getAccounts() != null) {
                for (Map<String, Object> account : observation.getAccounts()) {
                    addString(accountIds, account, "account_id");
                }
            }
            addString(paymentIds, observation.getDraft(), "payment_id");
            addString(paymentIds, observation.getDocument(), "payment_id");
            addString(paymentIds, observation.getAdditionalFields(), "payment_id");
        }
        String paymentId = arguments.getFilters().getPaymentId();
        if (arguments.getOperation() == BankReadOperation.GET_TRANSACTIONS && paymentId != null) {
            require(observations.stream()
                            .map(Observation::getTransactions)
                            .filter(Objects::nonNull)
                            .flatMap(List::stream)
                            .anyMatch(tx -> paymentId.equals(stringValue(tx.get("document_id")))),
                    "arguments.filters.payment_id", "unknown_document_id");
        }
        String accountId = arguments.getFilters().getAccountId();
        if (accountId != null && !accountIds.isEmpty()) {
            require(accountIds.contains(accountId), "arguments.filters.account_id", "unknown_account_id");
        }
        if (arguments.getOperation() == BankReadOperation.GET_PAYMENT_STATUS && !paymentIds.isEmpty()) {
            require(paymentIds.contains(arguments.getFilters().getPaymentId()),
                    "arguments.filters.payment_id", "unknown_payment_id");
        }
    }

    private void validateCandidates(ClarifyArguments arguments, List<Observation> observations, List<String> evidence) {
        List<String> requested = arguments.getCandidateIds();
        Set<String> citedCandidates = new HashSet<>();
        for (Observation observation : observations) {
            if (evidence.contains(observation.getId())) {
                for (Candidate candidate : observation.candidatesOrEmpty()) {
                    citedCandidates.add(candidate.getId());
                }
            }
        }
        Set<String> transactionDocuments = new HashSet<>();
        for (Observation observation : observations) {
            if (evidence.contains(observation.getId()) && observation.getTransactions() != null) {
                for (Map<String, Object> transaction : observation.getTransactions()) {
                    addString(transactionDocuments, transaction, "document_id");
                }
            }
        }
        if (requested == null || requested.isEmpty()) {
            require(observations.stream().noneMatch(observation -> observation.candidatesOrEmpty().size() > 1),
                    "arguments.candidate_ids", "missing_candidates");
        } else {
            Set<String> requestedIds = Set.copyOf(requested);
            require(citedCandidates.equals(requestedIds) || (citedCandidates.isEmpty()
                    && transactionDocuments.containsAll(requestedIds)), "arguments.candidate_ids", "invalid_candidates");
        }
    }

    private void validateDraft(DraftArguments arguments, List<Observation> observations) {
        boolean paymentDocumentObserved = observations.stream()
                .anyMatch(observation -> observation.getDocument() != null
                        || "payment_document".equals(observation.getKind()));
        require(!paymentDocumentObserved || arguments.getSourceDocumentId() != null,
                "arguments.source_document_id", "missing_document_reference");
        if (arguments.getSourceDocumentId() != null) {
            boolean matchesDocument = observations.stream()
                    .map(Observation::getDocument)
                    .filter(Objects::nonNull)
                    .anyMatch(doc -> matchesRequisites(arguments, doc, "document_id"));
            require(matchesDocument,
                    "arguments.source_document_id", "document_requisites_mismatch");
            return;
        }
        require(observations.stream().anyMatch(observation ->
                matchesField(observation.getAdditionalFields(), "account_id", arguments.getAccountId())
                        || matchesField(observation.getBalance(), "account_id", arguments.getAccountId())
                        || matchingEntry(observation.getAccounts(), "account_id", arguments.getAccountId())
                        || matchingEntry(observation.getTransactions(), "account_id", arguments.getAccountId())),
                "arguments.account_id", "unknown_account_id");
        require(observations.stream().anyMatch(observation ->
                matchesField(observation.getAdditionalFields(), "counterparty_id", arguments.getCounterpartyId())
                        || matchingEntry(observation.getTransactions(), "counterparty_id", arguments.getCounterpartyId())
                        || observation.candidatesOrEmpty().stream().map(Candidate::getId)
                        .anyMatch(arguments.getCounterpartyId()::equals)),
                "arguments.counterparty_id", "unknown_counterparty_id");
    }

    private boolean matchesRequisites(DraftArguments arguments, Map<String, Object> source, String docIdKey) {
        return arguments.getSourceDocumentId().equals(stringValue(source.get(docIdKey)))
                && arguments.getAccountId().equals(source.get("account_id"))
                && arguments.getCounterpartyId().equals(source.get("counterparty_id"))
                && arguments.getAmount().equals(source.get("amount"))
                && arguments.getCurrency().equals(source.get("currency"))
                && arguments.getPurpose().equals(source.get("purpose"));
    }

    private String stringValue(Object raw) {
        if (raw instanceof String str) {
            return str;
        }
        if (raw instanceof Number num) {
            return num.toString();
        }
        return null;
    }

    private void validateRule(SearchRulesArguments arguments, List<Observation> observations) {
        Set<String> knownRefusalRules = new HashSet<>();
        for (Observation observation : observations) {
            addString(knownRefusalRules, observation.getRejection(), "rule_id");
        }
        if (!knownRefusalRules.isEmpty()) {
            require(knownRefusalRules.contains(arguments.getRuleId()), "arguments.rule_id", "rule_id_mismatch");
        } else if (arguments.getRuleId() != null) {
            require(observations.stream().anyMatch(observation ->
                    matchingEntry(observation.getRules(), "rule_id", arguments.getRuleId())),
                    "arguments.rule_id", "unknown_rule_id");
        }
    }

    private void validateSources(AnswerArguments arguments, List<Observation> observations) {
        require(observations.isEmpty() || !arguments.getSources().isEmpty(),
                "arguments.sources", "missing_sources");
        Set<String> sources = new HashSet<>();
        for (Observation observation : observations) {
            sources.add(observation.getId());
            addString(sources, observation.getRejection(), "rule_id");
            addString(sources, observation.getDocument(), "document_id");
            addString(sources, observation.getDraft(), "draft_id");
            addString(sources, observation.getDraft(), "payment_id");
            addString(sources, observation.getBalance(), "account_id");
            addString(sources, observation.getForecast(), "forecast_id");
            addString(sources, observation.getForecast(), "account_id");
            addString(sources, observation.getAdditionalFields(), "account_id");
            addString(sources, observation.getAdditionalFields(), "document_id");
            addString(sources, observation.getAdditionalFields(), "payment_id");
            observation.candidatesOrEmpty().stream().map(Candidate::getId).forEach(sources::add);
            if (observation.getAccounts() != null) {
                for (Map<String, Object> account : observation.getAccounts()) {
                    addString(sources, account, "account_id");
                }
            }
            if (observation.getRules() != null) {
                for (Map<String, Object> rule : observation.getRules()) {
                    addString(sources, rule, "rule_id");
                }
            }
            if (observation.getTransactions() != null) {
                for (Map<String, Object> tx : observation.getTransactions()) {
                    addString(sources, tx, "document_id");
                    addString(sources, tx, "transaction_id");
                    addString(sources, tx, "account_id");
                    addString(sources, tx, "counterparty_id");
                }
            }
        }
        require(sources.containsAll(arguments.getSources()), "arguments.sources", "unknown_source_id");
    }

    private boolean matchingEntry(List<Map<String, Object>> entries, String key, String value) {
        return entries != null && entries.stream().anyMatch(entry -> matchesField(entry, key, value));
    }

    private boolean matchesField(Map<String, Object> entry, String key, String value) {
        return entry != null && value.equals(entry.get(key));
    }

    private void addString(Set<String> values, Map<String, Object> entry, String key) {
        if (entry != null && entry.get(key) instanceof String value && !value.isBlank()) {
            values.add(value);
        }
    }

    private void require(boolean valid, String field, String reason) {
        if (!valid) {
            throw invalid(field, reason);
        }
    }

    private LlmInvalidResponseException invalid(String field, String reason) {
        return new LlmInvalidResponseException("Invalid model decision", field, reason);
    }
}
