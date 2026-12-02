package com.bbagent.agent.step.application.context;

import com.bbagent.agent.step.adapter.llm.fake.FakeLlmClient;
import com.bbagent.agent.step.application.StepDecisionValidator;
import com.bbagent.agent.step.application.StepService;
import com.bbagent.agent.step.application.port.LlmInvalidResponseException;
import com.bbagent.agent.step.contract.ActionType;
import com.bbagent.agent.step.contract.AnswerArguments;
import com.bbagent.agent.step.contract.BankReadArguments;
import com.bbagent.agent.step.contract.StepRequest;
import com.bbagent.agent.step.contract.StepResponse;
import jakarta.validation.Validation;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.ObjectMapper;
import tools.jackson.databind.json.JsonMapper;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class PromptContextBuilderPiiTest {

    private final ObjectMapper mapper = JsonMapper.builder().build();

    @Test
    void masksIbanUsedAsAccountIdAndValidatesRestoredAccountAgainstObservations() throws Exception {
        StepRequest request = mapper.readValue("""
                {
                  "schema_version": 1, "run_id": "run_pii", "step_id": "step_pii", "trace_id": "trace_pii",
                  "message": "Уточни остаток", "history": [], "allowed_actions": ["bank_read"],
                  "observations": [{
                    "id": "obs_balance", "kind": "balance",
                    "balance": {"account_id": "BY20OLMP31350000001000000933", "available": "10.00"}
                  }]
                }
                """, StepRequest.class);
        FakeLlmClient model = new FakeLlmClient();
        model.enqueueResponse("""
                {
                  "step_id": "step_pii", "action": "bank_read",
                  "arguments": {"operation": "get_balance", "filters": {"account_id": "<IBAN_1>"}},
                  "evidence": ["obs_balance"]
                }
                """);
        StepService service = new StepService(new PromptContextBuilder(mapper, true), model,
                new StepDecisionValidator(mapper, Validation.buildDefaultValidatorFactory().getValidator()));

        BankReadArguments result = (BankReadArguments) service.decide(request).getArguments();
        assertThat(model.lastPrompt().orElseThrow().contextPayload())
                .contains("<IBAN_1>")
                .doesNotContain("BY20OLMP31350000001000000933");
        assertThat(result.getFilters().getAccountId()).isEqualTo("BY20OLMP31350000001000000933");
    }

    @Test
    void rejectsNegativePaymentBeforeCallingLiveModel() throws Exception {
        StepRequest request = mapper.readValue("""
                {
                  "schema_version": 1, "run_id": "run_pii", "step_id": "step_pii", "trace_id": "trace_pii",
                  "message": "Оплати счёт ООО Ромашка на −150 BYN за услуги", "history": [],
                  "observations": [], "allowed_actions": ["draft", "clarify"]
                }
                """, StepRequest.class);
        StepService service = new StepService(new PromptContextBuilder(mapper, true),
                prompt -> { throw new AssertionError("Invalid payment reached the model"); },
                new StepDecisionValidator(mapper, Validation.buildDefaultValidatorFactory().getValidator()));

        assertThat(service.decide(request).getAction()).isEqualTo(ActionType.CLARIFY);
    }

    @Test
    void tokenizesPromptAndDetokenizesValidatedStepServiceDecision() throws Exception {
        String requestJson = """
                {
                  "schema_version": 1,
                  "run_id": "run_pii_1",
                  "step_id": "step_pii_1",
                  "trace_id": "tr_pii_1",
                  "message": "Оплати по IBAN BY20OLMP31350000001000000933 УНП 190123456",
                  "history": [],
                  "observations": [
                    {
                      "id": "obs_cp_1",
                      "kind": "counterparty_candidates",
                      "candidates": [
                        {
                          "id": "cp_romashka_01",
                          "name": "ООО Ромашка",
                          "iban": "BY20OLMP31350000001000000933",
                          "unp": "190123456"
                        }
                      ]
                    }
                  ],
                  "allowed_actions": ["answer"]
                }
                """;
        StepRequest request = mapper.readValue(requestJson, StepRequest.class);

        PromptContextBuilder builder = new PromptContextBuilder(mapper, true);
        FakeLlmClient fakeLlm = new FakeLlmClient();
        fakeLlm.enqueueResponse("""
                {
                  "step_id": "step_pii_1",
                  "action": "answer",
                  "arguments": {
                    "text": "Найден получатель <CP_NAME_1>, IBAN <IBAN_1>, УНП <UNP_1>.",
                    "sources": ["obs_cp_1"]
                  },
                  "evidence": ["obs_cp_1"]
                }
                """);

        StepDecisionValidator validator = new StepDecisionValidator(
                mapper, Validation.buildDefaultValidatorFactory().getValidator());
        StepService stepService = new StepService(builder, fakeLlm, validator, new PiiTokenizer());

        StepResponse response = stepService.decide(request);

        String sentPayload = fakeLlm.lastPrompt().orElseThrow().contextPayload();
        assertThat(sentPayload)
                .contains("<IBAN_1>")
                .contains("<UNP_1>")
                .contains("<CP_NAME_1>")
                .contains("cp_romashka_01")
                .doesNotContain("BY20OLMP31350000001000000933")
                .doesNotContain("190123456")
                .doesNotContain("ООО Ромашка");

        AnswerArguments args = (AnswerArguments) response.getArguments();
        assertThat(args.getText())
                .isEqualTo("Найден получатель ООО Ромашка, IBAN [скрыто], УНП [скрыто].");
    }

    @Test
    void masksBelarusianIdentifiersAndRepeatedNamesAcrossPromptSections() throws Exception {
        StepRequest request = mapper.readValue("""
                {
                  "schema_version": 1, "run_id": "run_pii", "step_id": "step_pii", "trace_id": "trace_pii",
                  "message": "Счёт BY13 NBRB 3600 9000 0000 2Z00 AB00, УНП AB1234567, ООО Синтетика и <IBAN_99>",
                  "history": [{"role":"user","content":"Паспорт MP 1234567, код из СМС 638201. ООО Синтетика"}],
                  "allowed_actions": ["answer"],
                  "observations": [{
                    "id": "obs_cp", "kind": "counterparty_candidates",
                    "candidates": [{"id":"cp_001","name":"ООО Синтетика","unp":"190123456"}],
                    "record": {"payerUnp": 190123456, "personalNumber": "1234567A123AB4",
                               "registeredAddress": "Адрес тестовый", "purpose": "ООО Синтетика",
                               "cardSecurityCode": 512, "amount": "500.00"}
                  }]
                }
                """, StepRequest.class);

        assertThat(new PromptContextBuilder(mapper, true).build(request).contextPayload())
                .contains("<IBAN_1>", "<UNP_", "<CP_NAME_1>", "[REFERENCE]", "cp_001")
                .doesNotContain("<PERSONAL_ID_1>", "<PASSPORT_1>", "<ADDRESS_1>", "500.00")
                .doesNotContain("BY13 NBRB", "AB1234567", "190123456", "MP 1234567", "1234567A123AB4",
                        "Адрес тестовый", "ООО Синтетика", "638201", "cardSecurityCode", "<IBAN_99>");
    }

    @Test
    void rejectsUnissuedAccountAliasBeforeReturningBankAction() throws Exception {
        StepRequest request = mapper.readValue("""
                {
                  "schema_version": 1, "run_id": "run_pii", "step_id": "step_pii", "trace_id": "trace_pii",
                  "message": "Уточни остаток", "history": [], "allowed_actions": ["bank_read"], "observations": []
                }
                """, StepRequest.class);
        FakeLlmClient model = new FakeLlmClient();
        model.enqueueResponse("""
                {
                  "step_id": "step_pii", "action": "bank_read",
                  "arguments": {"operation": "get_balance", "filters": {"account_id": "<IBAN_543>"}},
                  "evidence": []
                }
                """);
        StepService service = new StepService(new PromptContextBuilder(mapper, true), model,
                new StepDecisionValidator(mapper, Validation.buildDefaultValidatorFactory().getValidator()));

        assertThatThrownBy(() -> service.decide(request))
                .isInstanceOf(LlmInvalidResponseException.class)
                .hasMessageContaining("privacy reference");
    }
}
