package com.bbagent.agent.step.application.context;

import com.bbagent.agent.step.contract.ActionType;
import com.bbagent.agent.step.contract.AnswerArguments;
import com.bbagent.agent.step.contract.ClarifyArguments;
import com.bbagent.agent.step.contract.DraftArguments;
import com.bbagent.agent.step.contract.StepResponse;
import org.junit.jupiter.api.Test;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectMapper;
import tools.jackson.databind.json.JsonMapper;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

class PiiTokenizerTest {

    private final PiiTokenizer tokenizer = new PiiTokenizer();
    private final ObjectMapper mapper = JsonMapper.builder().build();

    @Test
    void tokenizesBankingPiiDeterministicallyInTextAndJsonWhilePreservingIdsAndAmounts() throws Exception {
        PiiTokenizer.TokenMap map = tokenizer.newTokenMap();

        String text = "Переведи ООО Ромашка на IBAN BY20OLMP31350000001000000933, УНП 190123456, "
                + "БИК OLMPBY2X, тел. +375 29 123-45-67, email client@example.by, карта 4111 2222 3333 4444";
        String tokenizedText = tokenizer.tokenizeText(text, map);

        assertThat(tokenizedText)
                .contains("<IBAN_1>")
                .contains("УНП <UNP_1>")
                .contains("БИК <BIC_1>")
                .contains("<PHONE_1>")
                .contains("<EMAIL_1>")
                .contains("<PAN_1>")
                .doesNotContain("BY20OLMP31350000001000000933")
                .doesNotContain("190123456")
                .doesNotContain("OLMPBY2X")
                .doesNotContain("+375 29 123-45-67")
                .doesNotContain("client@example.by")
                .doesNotContain("4111 2222 3333 4444");

        // Same IBAN reuses <IBAN_1>
        assertThat(tokenizer.tokenizeText("Счёт BY20OLMP31350000001000000933", map))
                .isEqualTo("Счёт <IBAN_1>");

        JsonNode obs = mapper.readTree("""
                {
                  "id": "obs_1",
                  "account_id": "acc_byn_01",
                  "counterparty_id": "cp_romashka_01",
                  "amount": "1500.00",
                  "currency": "BYN",
                  "iban": "BY20OLMP31350000001000000933",
                  "unp": "190123456",
                  "counterparty_name": "ООО Ромашка",
                  "candidates": [
                    {"id": "cp_romashka_01", "name": "ООО Ромашка", "unp": "190123456", "iban": "BY20OLMP31350000001000000933"}
                  ]
                }
                """);
        JsonNode tokenizedObs = tokenizer.tokenizeNode(obs, map);

        assertThat(tokenizedObs.get("id").asString()).isEqualTo("obs_1");
        assertThat(tokenizedObs.get("account_id").asString()).isEqualTo("acc_byn_01");
        assertThat(tokenizedObs.get("counterparty_id").asString()).isEqualTo("cp_romashka_01");
        assertThat(tokenizedObs.get("amount").asString()).isEqualTo("1500.00");
        assertThat(tokenizedObs.get("currency").asString()).isEqualTo("BYN");
        assertThat(tokenizedObs.get("iban").asString()).isEqualTo("<IBAN_1>");
        assertThat(tokenizedObs.get("unp").asString()).isEqualTo("<UNP_1>");
        assertThat(tokenizedObs.get("counterparty_name").asString()).isEqualTo("<CP_NAME_1>");
        assertThat(tokenizedObs.get("candidates").get(0).get("id").asString()).isEqualTo("cp_romashka_01");
        assertThat(tokenizedObs.get("candidates").get(0).get("name").asString()).isEqualTo("<CP_NAME_1>");
    }

    @Test
    void detokenizesAnswerClarifyAndDraftArguments() {
        PiiTokenizer.TokenMap map = tokenizer.newTokenMap();
        String ibanToken = map.register("IBAN", "BY20OLMP31350000001000000933");
        String cpToken = map.register("CP_NAME", "ООО Ромашка");

        StepResponse answer = StepResponse.builder()
                .stepId("s1")
                .action(ActionType.ANSWER)
                .arguments(AnswerArguments.builder()
                        .text("Получатель " + cpToken + ", счёт " + ibanToken)
                        .sources(List.of("obs_1"))
                        .assumptions(List.of("Контрагент " + cpToken))
                        .nextStep("Подтвердите платёж для " + cpToken)
                        .build())
                .evidence(List.of("obs_1"))
                .build();

        StepResponse restoredAnswer = tokenizer.detokenize(answer, map);
        AnswerArguments ansArgs = (AnswerArguments) restoredAnswer.getArguments();
        assertThat(ansArgs.getText()).isEqualTo("Получатель ООО Ромашка, счёт [скрыто]");
        assertThat(ansArgs.getAssumptions()).containsExactly("Контрагент ООО Ромашка");
        assertThat(ansArgs.getNextStep()).isEqualTo("Подтвердите платёж для ООО Ромашка");
        assertThat(ansArgs.getSources()).containsExactly("obs_1");

        StepResponse clarify = StepResponse.builder()
                .stepId("s2")
                .action(ActionType.CLARIFY)
                .arguments(ClarifyArguments.builder()
                        .question("Подтвердить получателя " + cpToken + "?")
                        .candidateIds(List.of("cp_1"))
                        .options(List.of(cpToken))
                        .build())
                .evidence(List.of("obs_1"))
                .build();

        ClarifyArguments clarArgs = (ClarifyArguments) tokenizer.detokenize(clarify, map).getArguments();
        assertThat(clarArgs.getQuestion()).isEqualTo("Подтвердить получателя ООО Ромашка?");
        assertThat(clarArgs.getOptions()).containsExactly("ООО Ромашка");
        assertThat(clarArgs.getCandidateIds()).containsExactly("cp_1");

        StepResponse draft = StepResponse.builder()
                .stepId("s3")
                .action(ActionType.DRAFT)
                .arguments(DraftArguments.builder()
                        .accountId("acc_byn_01")
                        .counterpartyId("cp_1")
                        .amount("1500.00")
                        .currency("BYN")
                        .purpose("Оплата в адрес " + cpToken)
                        .build())
                .evidence(List.of("obs_1"))
                .build();

        DraftArguments draftArgs = (DraftArguments) tokenizer.detokenize(draft, map).getArguments();
        assertThat(draftArgs.getPurpose()).isEqualTo("Оплата в адрес ООО Ромашка");
        assertThat(draftArgs.getAccountId()).isEqualTo("acc_byn_01");
        assertThat(draftArgs.getCounterpartyId()).isEqualTo("cp_1");
    }
}
