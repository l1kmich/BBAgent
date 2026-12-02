package com.bbagent.agent.step.adapter.llm.fake;

import com.bbagent.agent.step.application.port.LlmClient;
import com.bbagent.agent.step.application.port.LlmException;
import com.bbagent.agent.step.application.port.LlmInvalidResponseException;
import com.bbagent.agent.step.application.port.LlmPrompt;
import com.bbagent.agent.step.application.port.LlmPromptMetadata;
import com.bbagent.agent.step.application.port.LlmRawOutput;
import com.bbagent.agent.step.application.port.LlmTimeoutException;
import com.bbagent.agent.step.application.port.LlmUnavailableException;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.ConfigDataApplicationContextInitializer;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import org.springframework.context.ApplicationContext;
import org.springframework.core.env.Environment;
import org.springframework.core.io.ByteArrayResource;
import org.springframework.test.context.ActiveProfiles;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

@SpringBootTest
@ActiveProfiles("test")
class FakeLlmClientTest {

    private final FakeLlmClient fakeLlmClient;
    private final ApplicationContext applicationContext;
    private final Environment environment;

    @Autowired
    FakeLlmClientTest(
            FakeLlmClient fakeLlmClient,
            ApplicationContext applicationContext,
            Environment environment
    ) {
        this.fakeLlmClient = fakeLlmClient;
        this.applicationContext = applicationContext;
        this.environment = environment;
    }

    @BeforeEach
    void setUp() {
        fakeLlmClient.reset();
    }

    @Test
    void testProfileActivatesFakeLlmClientWithEmptyApiKey() {
        assertThat(environment.getProperty("agent.llm.provider")).isEqualTo("fake");
        assertThat(environment.getProperty("agent.llm.api-key")).isEmpty();
        assertThat(applicationContext.getBean(LlmClient.class)).isSameAs(fakeLlmClient);
    }

    @Test
    void conditionalActivationCoexistsWithNonFakeProvider() {
        ApplicationContextRunner yamlRunner = new ApplicationContextRunner()
                .withInitializer(new ConfigDataApplicationContextInitializer())
                .withUserConfiguration(FakeLlmClient.class);

        yamlRunner.withPropertyValues("spring.profiles.active=test")
                .run(context -> {
                    assertThat(context).hasSingleBean(LlmClient.class);
                    assertThat(context).hasSingleBean(FakeLlmClient.class);
                    assertThat(context.getEnvironment().getProperty("agent.llm.api-key")).isEmpty();
                });

        yamlRunner.run(context -> {
            assertThat(context).doesNotHaveBean(FakeLlmClient.class);
            assertThat(context).doesNotHaveBean(LlmClient.class);
        });

        yamlRunner.withPropertyValues(
                        "spring.profiles.active=test",
                        "agent.llm.provider=openai-compatible"
                )
                .run(context -> {
                    assertThat(context).doesNotHaveBean(FakeLlmClient.class);
                    assertThat(context).doesNotHaveBean(LlmClient.class);
                });
    }

    @Test
    void configuredDefaultResponsePropertyWorksWithoutManualScript() {
        String configuredJson = "{\"step_id\":\"s1\",\"action\":\"answer\",\"arguments\":{\"text\":\"ok\",\"sources\":[]},\"evidence\":[]}";
        ApplicationContextRunner runner = new ApplicationContextRunner()
                .withUserConfiguration(FakeLlmClient.class)
                .withPropertyValues(
                        "agent.llm.provider=fake",
                        "agent.llm.model=custom-fake",
                        "agent.llm.fake.default-response=" + configuredJson
                );

        runner.run(context -> {
            FakeLlmClient client = context.getBean(FakeLlmClient.class);
            LlmPrompt prompt = samplePrompt("s1", List.of("answer"), "Сколько денег?");

            LlmRawOutput output = client.generate(prompt);

            assertThat(output.content()).isEqualTo(configuredJson);
            assertThat(output.model()).isEqualTo("custom-fake");
            assertThat(output.finishReason()).isEqualTo("stop");
            assertThat(client.lastPrompt()).contains(prompt);
        });
    }

    @Test
    void readmeAgroPromptReturnsControlledFixtureWithoutManualScripting() {
        LlmPrompt agroPrompt = new LlmPrompt(
                "System rules",
                "User: Заплати Агро 300 BYN\n<untrusted_observations>obs1 c1 Агро-Плюс c2 Агро Сервис</untrusted_observations>",
                LlmPromptMetadata.of("r1", "s2", "t1", List.of("clarify", "answer"))
        );

        LlmRawOutput output = fakeLlmClient.generate(agroPrompt);

        assertThat(output.content()).isEqualTo(
                "{\"step_id\":\"s2\",\"action\":\"clarify\",\"arguments\":{\"question\":\"Кого выбрать?\",\"candidate_ids\":[\"c1\",\"c2\"]},\"evidence\":[\"obs1\"]}"
        );
        assertThat(output.model()).isEqualTo("fake-model");
        assertThat(output.finishReason()).isEqualTo("stop");
        assertThat(output.metadata()).containsEntry("provider", "fake");
        assertThat(fakeLlmClient.lastPrompt()).contains(agroPrompt);
    }

    @Test
    void scriptedQueueHandlesValidDecisionFailuresAndMalformedOutputInFifoOrder() {
        String validJson = "{\"step_id\":\"s1\",\"action\":\"bank_read\",\"arguments\":{\"operation\":\"list_accounts\",\"filters\":{}},\"evidence\":[]}";
        String malformedJson = "{not-valid-json";

        fakeLlmClient
                .enqueueResponse(validJson)
                .enqueueUnavailable("Contour LLM returned 503")
                .enqueueTimeout("Contour LLM timed out after 5000ms")
                .enqueueInvalidOutput(malformedJson)
                .enqueueProviderInvalidResponse("Invalid action", "action", "disallowed_action");

        LlmPrompt first = samplePrompt("s1", List.of("bank_read"), "step-1");
        LlmPrompt second = samplePrompt("s2", List.of("clarify"), "step-2");
        LlmPrompt third = samplePrompt("s3", List.of("answer"), "step-3");
        LlmPrompt fourth = samplePrompt("s4", List.of("answer"), "step-4");
        LlmPrompt fifth = samplePrompt("s5", List.of("answer"), "step-5");

        LlmRawOutput firstOutput = fakeLlmClient.generate(first);
        assertThat(firstOutput.content()).isEqualTo(validJson);
        assertThat(firstOutput.finishReason()).isEqualTo("stop");

        assertThatThrownBy(() -> fakeLlmClient.generate(second))
                .isInstanceOf(LlmUnavailableException.class)
                .isInstanceOf(LlmException.class)
                .hasMessage("Contour LLM returned 503");

        assertThatThrownBy(() -> fakeLlmClient.generate(third))
                .isInstanceOf(LlmTimeoutException.class)
                .isInstanceOf(LlmException.class)
                .hasMessage("Contour LLM timed out after 5000ms");

        LlmRawOutput fourthOutput = fakeLlmClient.generate(fourth);
        assertThat(fourthOutput.content()).isEqualTo(malformedJson);
        assertThat(fourthOutput.finishReason()).isEqualTo("malformed");

        assertThatThrownBy(() -> fakeLlmClient.generate(fifth))
                .isInstanceOf(LlmInvalidResponseException.class)
                .isInstanceOf(LlmException.class)
                .satisfies(ex -> {
                    LlmInvalidResponseException invalidEx = (LlmInvalidResponseException) ex;
                    assertThat(invalidEx.getMessage()).isEqualTo("Invalid action");
                    assertThat(invalidEx.getDetails())
                            .containsExactly(new LlmInvalidResponseException.Violation("action", "disallowed_action"));
                });

        assertThat(fakeLlmClient.callCount()).isEqualTo(5);
        assertThat(fakeLlmClient.lastPrompt()).contains(fifth);
        assertThat(fakeLlmClient.recordedPrompts()).containsExactly(first, second, third, fourth, fifth);
    }

    @Test
    void stepMatcherAndDefaultOutcomeFollowDeterministicPrecedence() {
        fakeLlmClient
                .enqueueResponse("{\"queued\":true}")
                .whenStepId("s10", "{\"matched\":\"step-s10\"}")
                .whenPrompt(p -> p.contextPayload().contains("urgent"), "{\"matched\":\"predicate\"}")
                .setDefaultResponse("{\"matched\":\"default\"}");

        LlmPrompt p1 = samplePrompt("s10", List.of("answer"), "normal");
        LlmPrompt p2 = samplePrompt("s10", List.of("answer"), "normal");
        LlmPrompt p3 = samplePrompt("s99", List.of("answer"), "urgent request");
        LlmPrompt p4 = samplePrompt("s99", List.of("answer"), "regular request");

        assertThat(fakeLlmClient.generate(p1).content()).isEqualTo("{\"queued\":true}");
        assertThat(fakeLlmClient.generate(p2).content()).isEqualTo("{\"matched\":\"step-s10\"}");
        assertThat(fakeLlmClient.generate(p3).content()).isEqualTo("{\"matched\":\"predicate\"}");
        assertThat(fakeLlmClient.generate(p4).content()).isEqualTo("{\"matched\":\"default\"}");
    }

    @Test
    void strictModeRejectsUnscriptedPromptsIncludingReadmeAgro() {
        fakeLlmClient.setStrictMode(true);
        LlmPrompt agroPrompt = new LlmPrompt(
                "System rules",
                "User: Заплати Агро 300 BYN\n<untrusted_observations>obs1 c1 c2</untrusted_observations>",
                LlmPromptMetadata.of("r1", "s2", "t1", List.of("clarify"))
        );

        assertThatThrownBy(() -> fakeLlmClient.generate(agroPrompt))
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("stepId=s2");
        assertThat(fakeLlmClient.callCount()).isEqualTo(1);
    }

    @Test
    void enqueueFixtureReadsUtf8ResourceAndFailsExplicitlyWhenMissing() {
        String fixtureJson = "{\"step_id\":\"s7\",\"action\":\"answer\",\"arguments\":{\"text\":\"Дефицит 700 BYN\",\"sources\":[\"obs1\"]},\"evidence\":[\"obs1\"]}";
        fakeLlmClient
                .enqueueFixture(new ByteArrayResource(fixtureJson.getBytes(StandardCharsets.UTF_8)))
                .enqueueFixture("/application-test.yml");

        LlmRawOutput output = fakeLlmClient.generate(samplePrompt("s7", List.of("answer"), "Почему?"));
        assertThat(output.content()).isEqualTo(fixtureJson);

        LlmRawOutput classpathOutput = fakeLlmClient.generate(samplePrompt("s8", List.of("answer"), "Config check"));
        assertThat(classpathOutput.content()).contains("provider: fake");

        assertThatThrownBy(() -> fakeLlmClient.enqueueFixture("fixtures/does-not-exist.json"))
                .isInstanceOf(IllegalStateException.class)
                .hasMessageContaining("Failed to read LLM fixture resource");
    }

    @Test
    void recordedPromptsAreImmutableAndResetIsOrderIndependent() {
        FakeLlmClient isolated = new FakeLlmClient();
        assertThat(isolated.lastPrompt()).isEmpty();
        assertThat(isolated.recordedPrompts()).isEmpty();
        assertThat(isolated.callCount()).isZero();

        isolated.whenStepId("s1", "{\"step\":\"one\"}");
        LlmPrompt firstPrompt = samplePrompt("s1", List.of("answer"), "first");
        isolated.generate(firstPrompt);

        List<LlmPrompt> snapshot = isolated.recordedPrompts();
        assertThat(snapshot).containsExactly(firstPrompt);
        assertThatThrownBy(() -> snapshot.add(firstPrompt))
                .isInstanceOf(UnsupportedOperationException.class);

        isolated.clearRecordedPrompts();
        assertThat(isolated.callCount()).isZero();
        assertThat(isolated.lastPrompt()).isEmpty();
        assertThat(isolated.generate(firstPrompt).content()).isEqualTo("{\"step\":\"one\"}");

        isolated.reset();
        assertThat(isolated.callCount()).isZero();
        assertThatThrownBy(() -> isolated.generate(firstPrompt))
                .isInstanceOf(IllegalStateException.class);
    }

    @Test
    void promptAndRawOutputEnforceValidationDefensiveCopiesAndSecretSafeToString() {
        List<String> mutableActions = new ArrayList<>(List.of("clarify"));
        Map<String, String> mutableAttributes = new HashMap<>(Map.of("schema_version", "1"));
        LlmPromptMetadata metadata = new LlmPromptMetadata("r1", "s2", "t1", mutableActions, mutableAttributes);

        mutableActions.add("draft");
        mutableAttributes.put("injected", "bad");

        assertThat(metadata.allowedActions()).containsExactly("clarify");
        assertThat(metadata.attributes()).containsExactly(Map.entry("schema_version", "1"));

        LlmPrompt prompt = new LlmPrompt(
                "SECRET_SYSTEM_PROMPT",
                "UNTRUSTED_STATEMENT_TEXT_12345",
                metadata
        );
        assertThat(prompt.toString())
                .doesNotContain("SECRET_SYSTEM_PROMPT")
                .doesNotContain("UNTRUSTED_STATEMENT_TEXT_12345")
                .contains("stepId=s2");

        LlmRawOutput rawOutput = LlmRawOutput.of("SENSITIVE_MODEL_OUTPUT_TEXT", "fake-model");
        assertThat(rawOutput.toString())
                .doesNotContain("SENSITIVE_MODEL_OUTPUT_TEXT")
                .contains("contentLength=" + "SENSITIVE_MODEL_OUTPUT_TEXT".length());

        assertThatThrownBy(() -> new LlmPrompt("   ", "context"))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> new LlmPrompt("sys", null))
                .isInstanceOf(NullPointerException.class);
        assertThatThrownBy(() -> new LlmRawOutput(null))
                .isInstanceOf(NullPointerException.class);
        assertThatThrownBy(() -> new LlmRawOutput("ok", "m", "stop", -1L, Map.of()))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> new LlmInvalidResponseException.Violation(" ", "bad"))
                .isInstanceOf(IllegalArgumentException.class);
        assertThatThrownBy(() -> new LlmInvalidResponseException.Violation("action", " "))
                .isInstanceOf(IllegalArgumentException.class);
    }

    private LlmPrompt samplePrompt(String stepId, List<String> allowedActions, String contextPayload) {
        return LlmPrompt.of(
                "Trusted dialog instructions",
                contextPayload,
                LlmPromptMetadata.of("run-1", stepId, "trace-1", allowedActions)
        );
    }
}
