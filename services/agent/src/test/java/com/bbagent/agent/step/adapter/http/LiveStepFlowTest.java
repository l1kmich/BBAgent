package com.bbagent.agent.step.adapter.http;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.json.JsonMapper;
import tools.jackson.databind.node.ObjectNode;

import java.io.IOException;
import java.io.UncheckedIOException;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.stream.IntStream;

import static org.assertj.core.api.Assertions.assertThat;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT)
@Timeout(20)
class LiveStepFlowTest {

    private static final JsonMapper MAPPER = JsonMapper.builder().build();
    private static final ExecutorService PROVIDER_THREADS = Executors.newVirtualThreadPerTaskExecutor();
    private static final ConcurrentHashMap<String, JsonNode> PROMPTS = new ConcurrentHashMap<>();
    private static final ConcurrentHashMap<String, StalledResponse> STALLS = new ConcurrentHashMap<>();
    private static final HttpServer PROVIDER = startProvider();

    @LocalServerPort
    private int port;
    private final HttpClient caller = HttpClient.newHttpClient();

    @DynamicPropertySource
    static void configureLiveClient(DynamicPropertyRegistry registry) {
        registry.add("agent.publication.enabled", () -> false);
        registry.add("agent.llm.provider", () -> "openai-compatible");
        registry.add("agent.llm.base-url", () -> "http://127.0.0.1:" + PROVIDER.getAddress().getPort() + "/v1");
        registry.add("agent.llm.allowed-hosts", () -> "127.0.0.1");
        registry.add("agent.llm.model", () -> "synthetic-model");
        registry.add("agent.llm.api-key", () -> "synthetic-provider-key");
        registry.add("agent.llm.timeout-ms", () -> 2500);
        registry.add("agent.security.service-token", () -> "synthetic-service-token");
    }

    @AfterAll
    static void stopProvider() {
        PROVIDER.stop(0);
        PROVIDER_THREADS.shutdownNow();
    }

    @AfterEach
    void stopCaller() {
        caller.shutdownNow();
    }

    @Test
    void requestsBankReadThenAnswersWithTheObservationSuppliedByTheCaller() throws Exception {
        var initial = caller.send(request("read-balances"), HttpResponse.BodyHandlers.ofString());
        assertThat(initial.statusCode()).isEqualTo(200);
        JsonNode bankRead = MAPPER.readTree(initial.body());
        assertThat(bankRead.path("step_id").asText()).isEqualTo("read-balances");
        assertThat(bankRead.path("action").asText()).isEqualTo("bank_read");
        assertThat(bankRead.at("/arguments/operation").asText()).isEqualTo("list_accounts");

        try (var fixture = getClass().getResourceAsStream("/fixtures/observations/04-s1-accounts-and-balances.json")) {
            var followUp = (ObjectNode) MAPPER.readTree(fixture).required("step_request");
            followUp.put("run_id", "synthetic-run");
            followUp.put("trace_id", "synthetic-trace");
            var result = caller.send(request(followUp), HttpResponse.BodyHandlers.ofString());
            assertThat(result.statusCode()).isEqualTo(200);
            JsonNode answer = MAPPER.readTree(result.body());
            assertThat(answer.path("action").asText()).isEqualTo("answer");
            assertThat(answer.at("/arguments/text").asText()).isEqualTo("Доступно 3000.00 BYN и 500.00 USD.");
            assertThat(answer.at("/arguments/sources/0").asText()).isEqualTo("obs_bal_1");
            assertThat(answer.at("/evidence/0").asText()).isEqualTo("obs_bal_1");
        }

        assertThat(PROMPTS.get("read-balances").at("/messages/1/content").asText()).doesNotContain("obs_bal_1");
        assertThat(PROMPTS.get("step_s1_03").at("/messages/1/content").asText())
                .contains("synthetic-run", "obs_bal_1", "3000.00", "500.00");
    }

    @ParameterizedTest
    @ValueSource(ints = {200, 503})
    void handlesAStalledProviderBodyWithoutBlockingConcurrentSteps(int upstreamStatus) throws Exception {
        String stalledStep = "stalled-" + upstreamStatus;
        var stall = new StalledResponse(upstreamStatus, new CountDownLatch(1), new CountDownLatch(1));
        STALLS.put(stalledStep, stall);
        try {
            var stalled = caller.sendAsync(request(stalledStep), HttpResponse.BodyHandlers.ofString());
            assertThat(stall.started().await(5, TimeUnit.SECONDS)).isTrue();
            if (upstreamStatus == 503) {
                assertThat(stalled.get(1500, TimeUnit.MILLISECONDS).statusCode()).isEqualTo(503);
            }

            var healthy = IntStream.range(0, 12).mapToObj(index -> "healthy-" + upstreamStatus + "-" + index)
                    .map(id -> caller.sendAsync(request(id), HttpResponse.BodyHandlers.ofString())
                            .thenAccept(response -> {
                                assertThat(response.statusCode()).as("Response for %s: %s", id, response.body()).isEqualTo(200);
                                assertThat(MAPPER.readTree(response.body()).path("step_id").asText()).isEqualTo(id);
                                assertThat(PROMPTS.get(id).at("/messages/1/content").asText())
                                        .contains("Request for " + id).doesNotContain(stalledStep);
                            }))
                    .toList();

            for (var response : healthy) {
                response.get(8, TimeUnit.SECONDS);
            }
            var failure = stalled.get(8, TimeUnit.SECONDS);
            assertThat(failure.statusCode()).as("%s", failure.body()).isEqualTo(upstreamStatus == 200 ? 504 : 503);
            JsonNode error = MAPPER.readTree(failure.body());
            assertThat(error.path("code").asText()).isEqualTo(upstreamStatus == 200 ? "model_timeout" : "model_unavailable");
            assertThat(error.path("retryable").asBoolean()).isTrue();
            assertThat(error.path("step_id").asText()).isEqualTo(stalledStep);
        } finally {
            stall.release().countDown();
            STALLS.remove(stalledStep);
        }

        var recovery = caller.send(request(stalledStep), HttpResponse.BodyHandlers.ofString());
        assertThat(recovery.statusCode()).isEqualTo(200);
        assertThat(MAPPER.readTree(recovery.body()).path("step_id").asText()).isEqualTo(stalledStep);
    }

    private HttpRequest request(String stepId) {
        ObjectNode body = MAPPER.createObjectNode().put("schema_version", 1).put("run_id", "synthetic-run")
                .put("trace_id", "synthetic-trace").put("step_id", stepId).put("message", "Request for " + stepId);
        body.putArray("history");
        body.putArray("observations");
        body.putArray("allowed_actions").add("bank_read").add("answer");
        return request(body);
    }

    private HttpRequest request(JsonNode body) {
        return HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + "/steps"))
                .timeout(Duration.ofSeconds(8))
                .header("Content-Type", "application/json")
                .header("X-Service-Token", "synthetic-service-token")
                .POST(HttpRequest.BodyPublishers.ofString(body.toString()))
                .build();
    }

    private static HttpServer startProvider() {
        try {
            var server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
            server.setExecutor(PROVIDER_THREADS);
            server.createContext("/v1/chat/completions", LiveStepFlowTest::handleCompletion);
            server.start();
            return server;
        } catch (IOException ex) {
            throw new UncheckedIOException(ex);
        }
    }

    private static void handleCompletion(HttpExchange exchange) throws IOException {
        try (exchange) {
            JsonNode body = MAPPER.readTree(exchange.getRequestBody());
            if (!"POST".equals(exchange.getRequestMethod())
                    || !"Bearer synthetic-provider-key".equals(exchange.getRequestHeaders().getFirst("Authorization"))
                    || !"synthetic-model".equals(body.path("model").asText())
                    || !"system".equals(body.at("/messages/0/role").asText())
                    || !"user".equals(body.at("/messages/1/role").asText())) {
                exchange.sendResponseHeaders(400, -1);
                return;
            }

            String context = body.at("/messages/1/content").asText();
            String stepId = MAPPER.readTree(context.lines().skip(1).findFirst().orElseThrow())
                    .required("step_id").asText();
            PROMPTS.put(stepId, body);
            StalledResponse stall = STALLS.get(stepId);
            if (stall != null) {
                exchange.sendResponseHeaders(stall.status(), 0);
                exchange.getResponseBody().write('{');
                exchange.getResponseBody().flush();
                stall.started().countDown();
                try {
                    if (!stall.release().await(10, TimeUnit.SECONDS)) {
                        throw new IOException("Test did not release stalled response");
                    }
                } catch (InterruptedException ex) {
                    Thread.currentThread().interrupt();
                    throw new IOException("Stalled response interrupted", ex);
                }
                return;
            }

            ObjectNode completion = MAPPER.createObjectNode().put("model", "synthetic-model");
            completion.putArray("choices").addObject().put("finish_reason", "stop")
                    .putObject("message").put("content", decision(stepId));
            byte[] data = MAPPER.writeValueAsBytes(completion);
            exchange.getResponseHeaders().set("Content-Type", "application/json");
            exchange.sendResponseHeaders(200, data.length);
            exchange.getResponseBody().write(data);
        }
    }

    private static String decision(String stepId) {
        return switch (stepId) {
            case "read-balances" -> """
                    {"step_id":"read-balances","action":"bank_read",
                    "arguments":{"operation":"list_accounts","filters":{}},"evidence":[]}
                    """;
            case "step_s1_03" -> """
                    {"step_id":"step_s1_03","action":"answer","arguments":{
                    "text":"Доступно 3000.00 BYN и 500.00 USD.","sources":["obs_bal_1"]},"evidence":["obs_bal_1"]}
                    """;
            default -> """
                    {"step_id":"%s","action":"answer","arguments":{"text":"Synthetic answer","sources":[]},"evidence":[]}
                    """.formatted(stepId);
        };
    }

    private record StalledResponse(int status, CountDownLatch started, CountDownLatch release) {
    }
}
