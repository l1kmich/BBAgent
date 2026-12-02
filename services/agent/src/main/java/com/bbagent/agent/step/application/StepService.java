package com.bbagent.agent.step.application;

import com.bbagent.agent.step.application.context.PiiTokenizer;
import com.bbagent.agent.step.application.context.PromptContextBuilder;
import com.bbagent.agent.step.contract.ActionType;
import com.bbagent.agent.step.contract.ClarifyArguments;
import com.bbagent.agent.step.contract.StepRequest;
import com.bbagent.agent.step.contract.StepResponse;
import com.bbagent.agent.step.application.port.LlmClient;
import com.bbagent.agent.step.application.port.LlmException;
import lombok.RequiredArgsConstructor;

import java.util.List;
import java.util.regex.Pattern;

@RequiredArgsConstructor
public class StepService {

    private static final Pattern PAYMENT_INTENT = Pattern.compile(
            "(?iuU)\\b(?:оплат\\p{L}*|заплат\\p{L}*|перев\\p{L}*|плат[её]ж\\p{L}*|pay|transfer)\\b");
    private static final Pattern NEGATIVE_AMOUNT = Pattern.compile(
            "(?iuU)(?<![\\p{L}\\d])(?:[-−–—]|минус\\h+)\\h*\\d+(?:\\h\\d{3})*(?:[.,]\\d+)?"
                    + "\\h*(?:BYN|USD|EUR|RUB|руб\\p{L}*|бел\\p{L}*\\h+руб\\p{L}*)\\b");

    private final PromptContextBuilder prompts;
    private final LlmClient llm;
    private final StepDecisionValidator decisions;
    private final PiiTokenizer piiTokenizer;
    private final PublicationGate publication;

    public StepService(PromptContextBuilder prompts, LlmClient llm, StepDecisionValidator decisions) {
        this(prompts, llm, decisions, new PiiTokenizer(), null);
    }

    public StepService(PromptContextBuilder prompts, LlmClient llm, StepDecisionValidator decisions,
                       PiiTokenizer piiTokenizer) {
        this(prompts, llm, decisions, piiTokenizer, null);
    }

    public StepResponse decide(StepRequest request) {
        StepResponse safeReply = PaymentIntake.explainOrRefuse(request);
        if (safeReply != null) {
            return safeReply;
        }
        PaymentIntake.Details details = PaymentIntake.details(request);
        if (details != null) {
            StepResponse payment = GroundedBankWorkflow.intakePayment(request, details);
            if (payment != null) {
                return decisions.validateDecision(request, payment);
            }
        }
        if (details == null && !prompts.isPiiTokenizationEnabled()) {
            StepResponse clarification = PaymentIntake.clarifySpokenTransfer(request);
            if (clarification != null) {
                return clarification;
            }
        }
        StepResponse followUp = GroundedBankWorkflow.transactionPeriodFollowUp(request, decisions);
        if (followUp != null) {
            return decisions.validateDecision(request, followUp);
        }
        StepResponse shared = GroundedBankWorkflow.sharedQueries(request);
        if (shared != null) {
            return decisions.validateDecision(request, shared);
        }
        if ((prompts.isPiiTokenizationEnabled() || publication != null)
                && request.getAllowedActions().contains(ActionType.CLARIFY.getValue())
                && PAYMENT_INTENT.matcher(request.getMessage()).find()
                && NEGATIVE_AMOUNT.matcher(request.getMessage()).find()) {
            return StepResponse.builder()
                    .stepId(request.getStepId())
                    .action(ActionType.CLARIFY)
                    .arguments(ClarifyArguments.builder()
                            .question(PaymentIntake.POSITIVE_AMOUNT_QUESTION)
                            .build())
                    .evidence(List.of())
                    .build();
        }
        if (!prompts.isPiiTokenizationEnabled() && publication == null) {
            return decisions.validate(request, llm.generate(prompts.build(request)));
        }
        StepResponse workflowDecision = GroundedBankWorkflow.decide(request);
        if (workflowDecision != null) {
            return decisions.validateDecision(request, workflowDecision);
        }
        if (publication != null) {
            StepResponse lookup = publication.ruleLookup(request);
            if (lookup != null) {
                return lookup;
            }
        }
        if (!prompts.isPiiTokenizationEnabled()) {
            if (request.getObservations().stream().anyMatch(observation -> "knowledge".equals(observation.getSource()))) {
                return publication.fallback(request);
            }
            return decisions.validate(request, llm.generate(prompts.build(request)));
        }
        PromptContextBuilder.TokenizedPrompt tokenized = prompts.buildTokenized(request);
        try {
            StepResponse candidate = decisions.validate(request, llm.generate(tokenized.prompt()),
                    decision -> piiTokenizer.detokenize(decision, tokenized.tokenMap()));
            return publication == null ? candidate : publication.check(request, candidate, tokenized.prompt());
        } catch (LlmException ex) {
            if (publication == null || !request.isActionAllowed(ActionType.ANSWER)
                    || request.getObservations().isEmpty()) {
                throw ex;
            }
            return publication.fallback(request);
        }
    }

}
