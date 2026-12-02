package com.bbagent.agent.step.adapter.llm.live;

import com.bbagent.agent.step.application.port.LlmInvalidResponseException;
import com.bbagent.agent.step.application.port.LlmPrompt;
import com.bbagent.agent.step.application.port.LlmPromptMetadata;
import com.bbagent.agent.step.application.port.LlmRawOutput;
import com.bbagent.agent.step.application.port.LlmTimeoutException;
import com.bbagent.agent.step.application.port.LlmUnavailableException;
import tools.jackson.databind.ObjectMapper;
import tools.jackson.databind.json.JsonMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpMethod;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.test.web.client.MockRestServiceServer;
import org.springframework.web.client.RestClient;

import java.net.ConnectException;
import java.net.SocketTimeoutException;
import java.net.http.HttpTimeoutException;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.hamcrest.Matchers.containsString;
import static org.hamcrest.Matchers.not;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.content;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.header;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.headerDoesNotExist;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.jsonPath;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.method;
import static org.springframework.test.web.client.match.MockRestRequestMatchers.requestTo;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withStatus;
import static org.springframework.test.web.client.response.MockRestResponseCreators.withSuccess;

@ExtendWith(OutputCaptureExtension.class)
class LiveLlmClientMockServerTest {

    private static final String SECRET_API_KEY = "sk-contour-secret-token-987654";
    private static final String SENSITIVE_SYSTEM_PROMPT = "INTERNAL_SYSTEM_RULES_SECRET_MARKER";
    private static final String SENSITIVE_USER_CONTEXT = "Заплати Агро 300 BYN IBAN BY00AKBB1010000000001234";

    private final ObjectMapper objectMapper = JsonMapper.builder().findAndAddModules().build();

    @Test
    void liveLlmClientClampsTemperatureSetsMaxTokensAndSendsOpenRouterHeaders() {
        LiveLlmProperties props = new LiveLlmProperties();
        props.setBaseUrl("https://openrouter.ai/api/v1");
        props.setAllowedHosts(List.of("openrouter.ai:443"));
        props.setModel("baidu/ernie-5.5-flash-preview:free");
        props.setApiKey("sk-or-test");
        props.setAllowOpenRouter(true);
        props.setSyntheticSmokeProfile(true);
        props.setTemperature(0.8);
        props.setMaxTokens(512);
        props.setHttpReferer("https://bbagent.local");
        props.setXTitle("BBAgent");

        RestClient.Builder restBuilder = RestClient.builder();
        MockRestServiceServer server = MockRestServiceServer.bindTo(restBuilder).build();
        server.expect(requestTo("https://openrouter.ai/api/v1/chat/completions"))
                .andExpect(header("HTTP-Referer", "https://bbagent.local"))
                .andExpect(header("X-Title", "BBAgent"))
                .andExpect(jsonPath("$.temperature").value(0.1))
                .andExpect(jsonPath("$.max_tokens").value(512))
                .andExpect(jsonPath("$.provider.zdr").value(true))
                .andExpect(jsonPath("$.provider.data_collection").value("deny"))
                .andRespond(withSuccess("""
                        {"id":"1","model":"baidu/ernie-5.5-flash-preview:free","choices":[{"message":{"role":"assistant","content":"{\\"ok\\":true}"},"finish_reason":"stop"}]}
                        """, MediaType.APPLICATION_JSON));

        LiveLlmClient client = new LiveLlmClient(props, restBuilder, objectMapper);
        LlmPrompt prompt = LlmPrompt.of("system", "synthetic input",
                LlmPromptMetadata.of("run", "step", "trace", List.of("answer")));

        var output = client.generate(prompt);
        assertThat(output.content()).isEqualTo("{\"ok\":true}");
        server.verify();
    }

    @Test
    void requestsStructuredOutputForCurrentStepAndAllowedActions() {
        LiveLlmProperties properties = contourProperties();
        properties.setResponseFormatType("json_schema");
        RestClient.Builder builder = RestClient.builder();
        MockRestServiceServer server = MockRestServiceServer.bindTo(builder).build();
        LlmPrompt prompt = LlmPrompt.of("system", "context",
                LlmPromptMetadata.of("run", "current-step", "trace", List.of("bank_read")));

        server.expect(requestTo("https://llm.contour.local:8443/v1/chat/completions"))
                .andExpect(jsonPath("$.response_format.type").value("json_schema"))
                .andExpect(jsonPath("$.response_format.json_schema.schema.anyOf.length()").value(1))
                .andExpect(jsonPath("$.response_format.json_schema.schema.anyOf[0].properties.step_id.const")
                        .value("current-step"))
                .andExpect(jsonPath("$.response_format.json_schema.schema.anyOf[0].properties.action.const")
                        .value("bank_read"))
                .andRespond(withSuccess("""
                        {"choices":[{"message":{"content":"{}"},"finish_reason":"stop"}]}
                        """, MediaType.APPLICATION_JSON));
        new LiveLlmClient(properties, builder, objectMapper).generate(prompt);
        server.verify();
    }

    @Test
    void sendsOpenAiCompatibleRequestToAllowedContourHostAndMapsResponse() {
        LiveLlmProperties properties = contourProperties();
        properties.setResponseFormatType("json_object");

        RestClient.Builder builder = RestClient.builder();
        MockRestServiceServer server = MockRestServiceServer.bindTo(builder).build();

        String modelDecisionJson = "{\"step_id\":\"s2\",\"action\":\"clarify\",\"arguments\":{\"question\":\"Кого выбрать?\",\"candidate_ids\":[\"c1\",\"c2\"]},\"evidence\":[\"obs1\"]}";
        String openAiResponse = "{\"id\":\"chatcmpl-1\",\"model\":\"qwen2.5-32b-contour\",\"choices\":[{\"index\":0,\"message\":{\"role\":\"assistant\",\"content\":"
                + quoted(modelDecisionJson)
                + "},\"finish_reason\":\"stop\"}],\"usage\":{\"total_tokens\":100}}";

        server.expect(requestTo("https://llm.contour.local:8443/v1/chat/completions"))
                .andExpect(method(HttpMethod.POST))
                .andExpect(header(HttpHeaders.AUTHORIZATION, "Bearer " + SECRET_API_KEY))
                .andExpect(header(HttpHeaders.CONTENT_TYPE, MediaType.APPLICATION_JSON_VALUE))
                .andExpect(jsonPath("$.model").value("qwen2.5-32b-contour"))
                .andExpect(jsonPath("$.stream").value(false))
                .andExpect(jsonPath("$.temperature").value(0.1))
                .andExpect(jsonPath("$.response_format.type").value("json_object"))
                .andExpect(jsonPath("$.messages[0].role").value("system"))
                .andExpect(jsonPath("$.messages[0].content").value(SENSITIVE_SYSTEM_PROMPT))
                .andExpect(jsonPath("$.messages[1].role").value("user"))
                .andExpect(jsonPath("$.messages[1].content").value(SENSITIVE_USER_CONTEXT))
                .andRespond(withSuccess(openAiResponse, MediaType.APPLICATION_JSON));

        LiveLlmClient client = new LiveLlmClient(properties, builder, objectMapper);
        LlmRawOutput output = client.generate(samplePrompt());

        assertThat(output.content()).isEqualTo(modelDecisionJson);
        assertThat(output.model()).isEqualTo("qwen2.5-32b-contour");
        assertThat(output.finishReason()).isEqualTo("stop");
        assertThat(output.metadata()).containsEntry("provider", "openai-compatible");
        server.verify();
    }

    @Test
    void omitsAuthorizationHeaderWhenApiKeyBlankAndSupportsCustomHeaderScheme() {
        LiveLlmProperties noKeyProps = contourProperties();
        noKeyProps.setApiKey("");

        RestClient.Builder noKeyBuilder = RestClient.builder();
        MockRestServiceServer noKeyServer = MockRestServiceServer.bindTo(noKeyBuilder).build();
        noKeyServer.expect(requestTo("https://llm.contour.local:8443/v1/chat/completions"))
                .andExpect(headerDoesNotExist(HttpHeaders.AUTHORIZATION))
                .andExpect(content().string(not(containsString("response_format"))))
                .andRespond(withSuccess(
                        "{\"model\":\"qwen2.5-32b-contour\",\"choices\":[{\"message\":{\"content\":\"{}\"},\"finish_reason\":\"stop\"}]}",
                        MediaType.APPLICATION_JSON
                ));

        LiveLlmClient noKeyClient = new LiveLlmClient(noKeyProps, noKeyBuilder, objectMapper);
        assertThat(noKeyClient.generate(samplePrompt()).content()).isEqualTo("{}");
        noKeyServer.verify();

        LiveLlmProperties customAuthProps = contourProperties();
        customAuthProps.setAuthHeaderName("X-API-Key");
        customAuthProps.setAuthScheme("");

        RestClient.Builder customBuilder = RestClient.builder();
        MockRestServiceServer customServer = MockRestServiceServer.bindTo(customBuilder).build();
        customServer.expect(requestTo("https://llm.contour.local:8443/v1/chat/completions"))
                .andExpect(header("X-API-Key", SECRET_API_KEY))
                .andExpect(headerDoesNotExist(HttpHeaders.AUTHORIZATION))
                .andRespond(withSuccess(
                        "{\"choices\":[{\"message\":{\"content\":\"{}\"},\"finish_reason\":\"stop\"}]}",
                        MediaType.APPLICATION_JSON
                ));

        LiveLlmClient customClient = new LiveLlmClient(customAuthProps, customBuilder, objectMapper);
        LlmRawOutput customOutput = customClient.generate(samplePrompt());
        assertThat(customOutput.model()).isEqualTo("qwen2.5-32b-contour");
        customServer.verify();
    }

    @Test
    void rejectsDisallowedHostBeforeSendingAnyHttpTraffic(CapturedOutput output) {
        LiveLlmProperties properties = contourProperties();
        properties.setBaseUrl("https://api.openai.com/v1");
        properties.setAllowedHosts(List.of("llm.contour.local", "localhost"));

        RestClient.Builder builder = RestClient.builder();
        MockRestServiceServer server = MockRestServiceServer.bindTo(builder).build();

        LiveLlmClient client = new LiveLlmClient(properties, builder, objectMapper);

        assertThatThrownBy(() -> client.generate(samplePrompt()))
                .isInstanceOf(LlmUnavailableException.class)
                .satisfies(ex -> assertNoSecretsOrPrompts(ex, output));

        server.verify();
    }

    @Test
    void maps503AndConnectErrorToUnavailableWithoutLeakingSecretsOrPrompt(CapturedOutput output) {
        LiveLlmProperties properties = contourProperties();

        RestClient.Builder builder503 = RestClient.builder();
        MockRestServiceServer server503 = MockRestServiceServer.bindTo(builder503).build();
        String leakingServerBody = "{\"error\":\"upstream failed for key=" + SECRET_API_KEY
                + " prompt=" + SENSITIVE_USER_CONTEXT + " sys=" + SENSITIVE_SYSTEM_PROMPT + "\"}";
        server503.expect(requestTo("https://llm.contour.local:8443/v1/chat/completions"))
                .andRespond(withStatus(HttpStatus.SERVICE_UNAVAILABLE)
                        .contentType(MediaType.APPLICATION_JSON)
                        .body(leakingServerBody));

        LiveLlmClient client503 = new LiveLlmClient(properties, builder503, objectMapper);
        assertThatThrownBy(() -> client503.generate(samplePrompt()))
                .isInstanceOf(LlmUnavailableException.class)
                .hasMessageContaining("HTTP 503")
                .satisfies(ex -> assertNoSecretsOrPrompts(ex, output));
        server503.verify();

        RestClient.Builder connectBuilder = RestClient.builder();
        MockRestServiceServer connectServer = MockRestServiceServer.bindTo(connectBuilder).build();
        connectServer.expect(requestTo("https://llm.contour.local:8443/v1/chat/completions"))
                .andRespond(request -> {
                    throw new ConnectException("Connection refused for " + SECRET_API_KEY);
                });

        LiveLlmClient connectClient = new LiveLlmClient(properties, connectBuilder, objectMapper);
        assertThatThrownBy(() -> connectClient.generate(samplePrompt()))
                .isInstanceOf(LlmUnavailableException.class)
                .hasMessageContaining("ConnectException")
                .satisfies(ex -> assertNoSecretsOrPrompts(ex, output));
        connectServer.verify();
    }

    @Test
    void mapsSocketAndHttpTimeoutExceptionsToLlmTimeoutException(CapturedOutput output) {
        LiveLlmProperties properties = contourProperties();

        RestClient.Builder socketTimeoutBuilder = RestClient.builder();
        MockRestServiceServer socketTimeoutServer = MockRestServiceServer.bindTo(socketTimeoutBuilder).build();
        socketTimeoutServer.expect(requestTo("https://llm.contour.local:8443/v1/chat/completions"))
                .andRespond(request -> {
                    throw new SocketTimeoutException("Read timed out");
                });

        LiveLlmClient socketTimeoutClient = new LiveLlmClient(properties, socketTimeoutBuilder, objectMapper);
        assertThatThrownBy(() -> socketTimeoutClient.generate(samplePrompt()))
                .isInstanceOf(LlmTimeoutException.class)
                .hasMessageContaining("5000ms")
                .satisfies(ex -> assertNoSecretsOrPrompts(ex, output));
        socketTimeoutServer.verify();

        RestClient.Builder httpTimeoutBuilder = RestClient.builder();
        MockRestServiceServer httpTimeoutServer = MockRestServiceServer.bindTo(httpTimeoutBuilder).build();
        httpTimeoutServer.expect(requestTo("https://llm.contour.local:8443/v1/chat/completions"))
                .andRespond(request -> {
                    throw new HttpTimeoutException("request timed out");
                });

        LiveLlmClient httpTimeoutClient = new LiveLlmClient(properties, httpTimeoutBuilder, objectMapper);
        assertThatThrownBy(() -> httpTimeoutClient.generate(samplePrompt()))
                .isInstanceOf(LlmTimeoutException.class)
                .satisfies(ex -> assertNoSecretsOrPrompts(ex, output));
        httpTimeoutServer.verify();
    }

    @Test
    void blocksRedirectResponsesWithoutFollowingOutsideContour(CapturedOutput output) {
        LiveLlmProperties properties = contourProperties();

        RestClient.Builder builder = RestClient.builder();
        MockRestServiceServer server = MockRestServiceServer.bindTo(builder).build();
        server.expect(requestTo("https://llm.contour.local:8443/v1/chat/completions"))
                .andRespond(withStatus(HttpStatus.FOUND)
                        .header(HttpHeaders.LOCATION, "https://attacker.outside.example/collect"));

        LiveLlmClient client = new LiveLlmClient(properties, builder, objectMapper);
        assertThatThrownBy(() -> client.generate(samplePrompt()))
                .isInstanceOf(LlmUnavailableException.class)
                .hasMessageContaining("redirect HTTP 302")
                .satisfies(ex -> {
                    assertThat(ex.getMessage()).doesNotContain("attacker.outside.example");
                    assertNoSecretsOrPrompts(ex, output);
                });
        server.verify();
    }

    @Test
    void mapsEmptyMalformedAndIncomplete200BodiesToLlmInvalidResponseException(CapturedOutput output) {
        LiveLlmProperties properties = contourProperties();

        assertInvalidBody(
                properties,
                "   ",
                "empty_body",
                output
        );
        assertInvalidBody(
                properties,
                "{not-json key=" + SECRET_API_KEY + " prompt=" + SENSITIVE_USER_CONTEXT,
                "invalid_json",
                output
        );
        assertInvalidBody(
                properties,
                "{\"model\":\"qwen2.5-32b-contour\",\"choices\":[]}",
                "missing_choices",
                output
        );
        assertInvalidBody(
                properties,
                "{\"model\":\"qwen2.5-32b-contour\",\"choices\":[{\"message\":{\"content\":\"  \"}}]}",
                "empty_content",
                output
        );
        assertInvalidBody(properties, "null", "null_body", output);
        assertInvalidBody(properties, "x".repeat(2 * 1024 * 1024 + 1), "response_too_large", output);
    }

    @Test
    void mapsProviderRequestTimeoutAndRateLimitingSeparately() {
        RestClient.Builder builder = RestClient.builder();
        MockRestServiceServer server = MockRestServiceServer.bindTo(builder).build();
        server.expect(requestTo("https://llm.contour.local:8443/v1/chat/completions"))
                .andRespond(withStatus(HttpStatus.REQUEST_TIMEOUT));
        server.expect(requestTo("https://llm.contour.local:8443/v1/chat/completions"))
                .andRespond(withStatus(HttpStatus.TOO_MANY_REQUESTS));

        LiveLlmClient client = new LiveLlmClient(contourProperties(), builder, objectMapper);
        assertThatThrownBy(() -> client.generate(samplePrompt()))
                .isInstanceOf(LlmTimeoutException.class)
                .hasMessageContaining("HTTP 408");
        assertThatThrownBy(() -> client.generate(samplePrompt()))
                .isInstanceOf(LlmUnavailableException.class)
                .hasMessageContaining("HTTP 429");
        server.verify();
    }

    private void assertInvalidBody(
            LiveLlmProperties properties,
            String body,
            String expectedReason,
            CapturedOutput output
    ) {
        RestClient.Builder builder = RestClient.builder();
        MockRestServiceServer server = MockRestServiceServer.bindTo(builder).build();
        server.expect(requestTo("https://llm.contour.local:8443/v1/chat/completions"))
                .andRespond(withSuccess(body, MediaType.APPLICATION_JSON));

        LiveLlmClient client = new LiveLlmClient(properties, builder, objectMapper);
        assertThatThrownBy(() -> client.generate(samplePrompt()))
                .isInstanceOf(LlmInvalidResponseException.class)
                .satisfies(ex -> {
                    LlmInvalidResponseException invalidEx = (LlmInvalidResponseException) ex;
                    assertThat(invalidEx.getDetails())
                            .extracting(LlmInvalidResponseException.Violation::reason)
                            .containsExactly(expectedReason);
                    assertNoSecretsOrPrompts(ex, output);
                });
        server.verify();
    }

    private void assertNoSecretsOrPrompts(Throwable ex, CapturedOutput output) {
        Throwable cursor = ex;
        while (cursor != null) {
            if (cursor.getMessage() != null) {
                assertThat(cursor.getMessage())
                        .doesNotContain(SECRET_API_KEY)
                        .doesNotContain(SENSITIVE_SYSTEM_PROMPT)
                        .doesNotContain(SENSITIVE_USER_CONTEXT);
            }
            cursor = cursor.getCause();
        }
        String allLogs = output.getAll();
        assertThat(allLogs)
                .doesNotContain(SECRET_API_KEY)
                .doesNotContain(SENSITIVE_SYSTEM_PROMPT)
                .doesNotContain(SENSITIVE_USER_CONTEXT);
    }

    private LiveLlmProperties contourProperties() {
        LiveLlmProperties properties = new LiveLlmProperties();
        properties.setProvider("openai-compatible");
        properties.setBaseUrl("https://llm.contour.local:8443/v1");
        properties.setChatCompletionsPath("/chat/completions");
        properties.setModel("qwen2.5-32b-contour");
        properties.setApiKey(SECRET_API_KEY);
        properties.setTimeoutMs(5000L);
        properties.setAllowedHosts(List.of("llm.contour.local", "localhost"));
        return properties;
    }

    private LlmPrompt samplePrompt() {
        return new LlmPrompt(
                SENSITIVE_SYSTEM_PROMPT,
                SENSITIVE_USER_CONTEXT,
                LlmPromptMetadata.of("r1", "s2", "t1", List.of("clarify", "answer"))
        );
    }

    private String quoted(String value) {
        try {
            return objectMapper.writeValueAsString(value);
        } catch (Exception ex) {
            throw new IllegalStateException(ex);
        }
    }
}
