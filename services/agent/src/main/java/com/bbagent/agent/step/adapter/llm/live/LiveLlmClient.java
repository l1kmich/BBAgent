package com.bbagent.agent.step.adapter.llm.live;

import com.bbagent.agent.step.application.port.LlmClient;
import com.bbagent.agent.step.application.port.InferenceBudget;
import com.bbagent.agent.step.application.port.LlmInvalidResponseException;
import com.bbagent.agent.step.application.port.LlmPrompt;
import com.bbagent.agent.step.application.port.LlmPromptMetadata;
import com.bbagent.agent.step.application.port.LlmRawOutput;
import com.bbagent.agent.step.application.port.LlmTimeoutException;
import com.bbagent.agent.step.application.port.LlmUnavailableException;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.ObjectMapper;
import lombok.extern.slf4j.Slf4j;
import org.springframework.ai.chat.messages.SystemMessage;
import org.springframework.ai.chat.messages.UserMessage;
import org.springframework.ai.chat.prompt.Prompt;
import org.springframework.http.HttpStatusCode;
import org.springframework.http.MediaType;
import org.springframework.http.client.JdkClientHttpRequestFactory;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.web.client.RestClient;
import org.springframework.web.client.RestClientException;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InterruptedIOException;
import java.net.SocketTimeoutException;
import java.net.ProxySelector;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpTimeoutException;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.Collections;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.TimeoutException;
import java.util.concurrent.atomic.AtomicBoolean;

@Slf4j
public class LiveLlmClient implements LlmClient {

    private static final int MAX_RESPONSE_BYTES = 2 * 1024 * 1024;
    private static final int READ_BUFFER_BYTES = 8192;

    private final LiveLlmProperties properties;
    private final RestClient restClient;
    private final ObjectMapper objectMapper;
    private final ContourAllowlistValidator allowlistValidator;

    public LiveLlmClient(
            LiveLlmProperties properties,
            RestClient.Builder restClientBuilder,
            ObjectMapper objectMapper
    ) {
        this(properties, restClientBuilder, objectMapper, new ContourAllowlistValidator());
    }

    LiveLlmClient(
            LiveLlmProperties properties,
            RestClient.Builder restClientBuilder,
            ObjectMapper objectMapper,
            ContourAllowlistValidator allowlistValidator
    ) {
        this.properties = Objects.requireNonNull(properties, "properties must not be null");
        this.restClient = Objects.requireNonNull(restClientBuilder, "restClientBuilder must not be null").build();
        this.objectMapper = Objects.requireNonNull(objectMapper, "objectMapper must not be null");
        this.allowlistValidator = Objects.requireNonNull(allowlistValidator, "allowlistValidator must not be null");
    }

    public static LiveLlmClient create(LiveLlmProperties properties, ObjectMapper objectMapper) {
        Objects.requireNonNull(properties, "properties must not be null");
        Duration connectTimeout = properties.resolvedConnectTimeout();
        Duration readTimeout = properties.resolvedReadTimeout();

        HttpClient httpClient = HttpClient.newBuilder()
                .connectTimeout(connectTimeout)
                .followRedirects(HttpClient.Redirect.NEVER)
                .proxy(ProxySelector.of(null))
                .build();

        JdkClientHttpRequestFactory requestFactory = new JdkClientHttpRequestFactory(httpClient);
        requestFactory.setReadTimeout(readTimeout);

        RestClient.Builder builder = RestClient.builder().requestFactory(requestFactory);
        return new LiveLlmClient(properties, builder, objectMapper);
    }

    @Override
    public LlmRawOutput generate(LlmPrompt prompt) {
        Objects.requireNonNull(prompt, "prompt must not be null");
        validateRuntimeProperties();

        LlmPromptMetadata metadata = prompt.metadata();
        String safeStepId = sanitizeIdentifier(metadata.stepId());
        String safeTraceId = sanitizeIdentifier(metadata.traceId());

        URI endpointUri = allowlistValidator.validateAndResolve(properties);
        String endpointSummary = allowlistValidator.safeEndpointSummary(endpointUri);
        int inputUnits = prompt.systemInstructions().getBytes(StandardCharsets.UTF_8).length
                + prompt.contextPayload().getBytes(StandardCharsets.UTF_8).length + 128;
        if (inputUnits > properties.getMaxInputUnits()) {
            throw new LlmInvalidResponseException("Prompt exceeds input budget", "prompt", "input_budget");
        }
        byte[] payload = serializeRequest(prompt, endpointUri);
        InferenceBudget.startCall(properties.resolvedReadTimeout().toMillis());

        long startNanos = System.nanoTime();
        AtomicBoolean metered = new AtomicBoolean();
        log.debug(
                "Sending live LLM request to contour endpoint={}, model={}, stepId={}, traceId={}",
                endpointSummary,
                properties.getModel(),
                safeStepId,
                safeTraceId
        );

        try {
            RestClient.RequestBodySpec requestSpec = restClient.post()
                    .uri(endpointUri)
                    .contentType(MediaType.APPLICATION_JSON)
                    .accept(MediaType.APPLICATION_JSON);

            if (properties.hasApiKey()) {
                requestSpec.header(resolveAuthHeaderName(), formatAuthHeaderValue());
            }
            if (properties.getHttpReferer() != null && !properties.getHttpReferer().isBlank()) {
                requestSpec.header("HTTP-Referer", properties.getHttpReferer().trim());
            }
            if (properties.getXTitle() != null && !properties.getXTitle().isBlank()) {
                requestSpec.header("X-Title", properties.getXTitle().trim());
            }

            return requestSpec
                    .body(payload)
                    .exchange((request, response) -> {
                        try (InputStream responseBody = response.getBody()) {
                            return handleResponse(response.getStatusCode(), responseBody, endpointSummary,
                                    safeStepId, safeTraceId, startNanos, metered);
                        }
                    }, false);
        } catch (ResourceAccessException ex) {
            long latencyMs = elapsedMillis(startNanos);
            if (isTimeoutFailure(ex)) {
                log.warn(
                        "Live LLM contour request timed out endpoint={}, stepId={}, traceId={}, latencyMs={}",
                        endpointSummary,
                        safeStepId,
                        safeTraceId,
                        latencyMs
                );
                throw new LlmTimeoutException(
                        "LLM contour request timed out after "
                                + properties.resolvedReadTimeout().toMillis()
                                + "ms for stepId="
                                + safeStepId
                );
            }
            String causeType = extractSafeRootCauseName(ex);
            log.warn(
                    "Live LLM contour endpoint unreachable endpoint={}, stepId={}, traceId={}, cause={}, latencyMs={}",
                    endpointSummary,
                    safeStepId,
                    safeTraceId,
                    causeType,
                    latencyMs
            );
            throw new LlmUnavailableException(
                    "LLM contour endpoint unavailable (" + causeType + ") for stepId=" + safeStepId
            );
        } catch (RestClientException ex) {
            long latencyMs = elapsedMillis(startNanos);
            String exceptionType = ex.getClass().getSimpleName();
            log.warn(
                    "Live LLM contour transport failure endpoint={}, stepId={}, traceId={}, error={}, latencyMs={}",
                    endpointSummary,
                    safeStepId,
                    safeTraceId,
                    exceptionType,
                    latencyMs
            );
            throw new LlmUnavailableException(
                    "LLM contour transport failure (" + exceptionType + ") for stepId=" + safeStepId
            );
        } finally {
            if (!metered.get()) {
                logUsage(safeTraceId, safeStepId, null, elapsedMillis(startNanos));
            }
        }
    }

    private void validateRuntimeProperties() {
        if (properties.getModel() == null || properties.getModel().isBlank()) {
            throw new LlmUnavailableException("LLM model is not configured");
        }
        try {
            properties.resolvedReadTimeout();
            properties.resolvedConnectTimeout();
            properties.resolvedMaxTokens();
        } catch (IllegalArgumentException ex) {
            throw new LlmUnavailableException("LLM configuration invalid: " + ex.getMessage());
        }
    }

    private byte[] serializeRequest(LlmPrompt prompt, URI endpointUri) {
        Prompt chatPrompt = new Prompt(List.of(
                new SystemMessage(prompt.systemInstructions()),
                new UserMessage(prompt.contextPayload())
        ));
        OpenAiChatProtocol.ResponseFormat responseFormat = null;
        String format = properties.getResponseFormatType();
        if (format != null && !format.isBlank()) {
            format = format.trim();
            OpenAiChatProtocol.JsonSchema schema = null;
            if ("json_schema".equals(format)) {
                schema = "verifier".equals(properties.getRole())
                        ? StepResponseSchema.verification(prompt.metadata()) : StepResponseSchema.forPrompt(prompt.metadata());
            }
            responseFormat = new OpenAiChatProtocol.ResponseFormat(format, schema);
        }
        OpenAiChatProtocol.ChatCompletionRequest requestBody = new OpenAiChatProtocol.ChatCompletionRequest(
                properties.getModel().trim(),
                chatPrompt.getInstructions().stream()
                        .map(message -> new OpenAiChatProtocol.ChatMessage(
                                message.getMessageType().getValue(), message.getText()))
                        .toList(),
                properties.resolvedTemperature(),
                properties.resolvedMaxTokens(),
                false,
                responseFormat,
                ContourAllowlistValidator.isOpenRouter(endpointUri)
                        ? new OpenAiChatProtocol.ProviderPolicy(true, "deny",
                                "json_schema".equals(format) ? true : null) : null,
                ContourAllowlistValidator.isOpenRouter(endpointUri) ? Map.of("enabled", false) : null
        );
        try {
            return objectMapper.writeValueAsBytes(requestBody);
        } catch (JacksonException ex) {
            throw new LlmUnavailableException("Failed to serialize LLM contour request payload");
        }
    }

    private LlmRawOutput handleResponse(
            HttpStatusCode status,
            InputStream responseBody,
            String endpointSummary,
            String safeStepId,
            String safeTraceId,
            long startNanos,
            AtomicBoolean metered
    ) throws IOException {
        long latencyMs = elapsedMillis(startNanos);

        if (status.is3xxRedirection()) {
            log.warn(
                    "Blocked HTTP redirect from LLM contour endpoint={}, status={}, stepId={}, traceId={}, latencyMs={}",
                    endpointSummary,
                    status.value(),
                    safeStepId,
                    safeTraceId,
                    latencyMs
            );
            throw new LlmUnavailableException(
                    "LLM contour endpoint returned redirect HTTP "
                            + status.value()
                            + "; redirects are blocked to keep traffic inside contour"
            );
        }

        if (status.value() == 408) {
            log.warn(
                    "LLM contour endpoint returned HTTP 408 timeout endpoint={}, stepId={}, traceId={}, latencyMs={}",
                    endpointSummary,
                    safeStepId,
                    safeTraceId,
                    latencyMs
            );
            throw new LlmTimeoutException("LLM contour endpoint returned HTTP 408 for stepId=" + safeStepId);
        }

        if (!status.is2xxSuccessful()) {
            log.warn(
                    "LLM contour endpoint error endpoint={}, status={}, stepId={}, traceId={}, latencyMs={}",
                    endpointSummary,
                    status.value(),
                    safeStepId,
                    safeTraceId,
                    latencyMs
            );
            throw new LlmUnavailableException(
                    "LLM contour endpoint returned HTTP " + status.value() + " for stepId=" + safeStepId
            );
        }

        String rawBody;
        try {
            rawBody = readBoundedUtf8(responseBody);
        } catch (IOException ex) {
            if (elapsedMillis(startNanos) >= properties.getTimeoutMs() && !isTimeoutFailure(ex)) {
                var timeout = new HttpTimeoutException("LLM contour response body exceeded the configured deadline");
                timeout.initCause(ex);
                throw timeout;
            }
            throw ex;
        }
        latencyMs = elapsedMillis(startNanos);
        if (rawBody.isBlank()) {
            log.warn(
                    "LLM contour endpoint returned empty body endpoint={}, stepId={}, traceId={}, latencyMs={}",
                    endpointSummary,
                    safeStepId,
                    safeTraceId,
                    latencyMs
            );
            throw new LlmInvalidResponseException(
                    "LLM contour response body is empty",
                    "response",
                    "empty_body"
            );
        }

        OpenAiChatProtocol.ChatCompletionResponse parsed = parseResponseBody(
                rawBody,
                endpointSummary,
                safeStepId,
                safeTraceId,
                latencyMs
        );
        logUsage(safeTraceId, safeStepId, parsed.usage(), latencyMs);
        if (parsed.usage() != null) {
            InferenceBudget.recordUsage(parsed.usage().input(), parsed.usage().output());
        }
        metered.set(true);
        return extractRawOutput(parsed, endpointSummary, safeStepId, safeTraceId, latencyMs);
    }

    private void logUsage(String traceId, String stepId, OpenAiChatProtocol.Usage usage, long latencyMs) {
        Long cached = usage == null || usage.details() == null ? null : usage.details().cached();
        log.info("llm_usage role={} model={} traceId={} stepId={} input={} output={} cached={} latency_ms={}",
                properties.getRole(), sanitizeIdentifier(properties.getModel()), traceId, stepId,
                tokenCount(usage == null ? null : usage.input()), tokenCount(usage == null ? null : usage.output()),
                tokenCount(cached), latencyMs);
    }

    private String tokenCount(Long value) {
        return value == null || value < 0 ? "unknown" : value.toString();
    }

    private OpenAiChatProtocol.ChatCompletionResponse parseResponseBody(
            String rawBody,
            String endpointSummary,
            String safeStepId,
            String safeTraceId,
            long latencyMs
    ) {
        try {
            OpenAiChatProtocol.ChatCompletionResponse parsed = objectMapper.readValue(
                    rawBody,
                    OpenAiChatProtocol.ChatCompletionResponse.class
            );
            if (parsed == null) {
                throw new LlmInvalidResponseException(
                        "LLM contour response body decoded to null",
                        "response",
                        "null_body"
                );
            }
            return parsed;
        } catch (JacksonException ex) {
            log.warn(
                    "LLM contour endpoint returned non-JSON or malformed payload endpoint={}, stepId={}, traceId={}, latencyMs={}",
                    endpointSummary,
                    safeStepId,
                    safeTraceId,
                    latencyMs
            );
            throw new LlmInvalidResponseException(
                    "LLM contour response is not valid JSON",
                    "response",
                    "invalid_json"
            );
        }
    }

    private LlmRawOutput extractRawOutput(
            OpenAiChatProtocol.ChatCompletionResponse parsed,
            String endpointSummary,
            String safeStepId,
            String safeTraceId,
            long latencyMs
    ) {
        List<OpenAiChatProtocol.ChatChoice> choices = parsed.choices();
        if (choices == null || choices.isEmpty()) {
            log.warn(
                    "LLM contour response missing choices endpoint={}, stepId={}, traceId={}, latencyMs={}",
                    endpointSummary,
                    safeStepId,
                    safeTraceId,
                    latencyMs
            );
            throw new LlmInvalidResponseException(
                    "LLM contour response contains no choices",
                    "choices",
                    "missing_choices"
            );
        }
        OpenAiChatProtocol.ChatChoice firstChoice = choices.get(0);
        if (firstChoice == null || firstChoice.message() == null || firstChoice.message().content() == null
                || firstChoice.message().content().isBlank()) {
            log.warn(
                    "LLM contour response missing message content endpoint={}, stepId={}, traceId={}, latencyMs={}",
                    endpointSummary,
                    safeStepId,
                    safeTraceId,
                    latencyMs
            );
            throw new LlmInvalidResponseException(
                    "LLM contour response contains empty assistant content",
                    "choices[0].message.content",
                    "empty_content"
            );
        }

        String resolvedModel = parsed.model() != null && !parsed.model().isBlank()
                ? parsed.model()
                : properties.getModel();
        String finishReason = firstChoice.finishReason();
        log.debug(
                "Received live LLM response endpoint={}, model={}, finishReason={}, stepId={}, traceId={}, latencyMs={}",
                endpointSummary,
                sanitizeIdentifier(resolvedModel),
                sanitizeIdentifier(finishReason),
                safeStepId,
                safeTraceId,
                latencyMs
        );

        return new LlmRawOutput(
                unwrapJsonFence(firstChoice.message().content()),
                resolvedModel,
                finishReason,
                latencyMs,
                Map.of("provider", resolveProviderLabel())
        );
    }

    private String readBoundedUtf8(InputStream bodyStream) throws IOException {
        if (bodyStream == null) {
            return "";
        }
        ByteArrayOutputStream buffer = new ByteArrayOutputStream();
        byte[] chunk = new byte[READ_BUFFER_BYTES];
        int totalRead = 0;
        int bytesRead;
        while ((bytesRead = bodyStream.read(chunk)) != -1) {
            totalRead += bytesRead;
            if (totalRead > MAX_RESPONSE_BYTES) {
                throw new LlmInvalidResponseException(
                        "LLM contour response exceeds maximum allowed size",
                        "response",
                        "response_too_large"
                );
            }
            buffer.write(chunk, 0, bytesRead);
        }
        return buffer.toString(StandardCharsets.UTF_8);
    }

    private boolean isTimeoutFailure(Throwable throwable) {
        Set<Throwable> visited = Collections.newSetFromMap(new IdentityHashMap<>());
        Throwable current = throwable;
        while (current != null && visited.add(current)) {
            if (current instanceof HttpTimeoutException
                    || current instanceof SocketTimeoutException
                    || current instanceof TimeoutException) {
                return true;
            }
            if (current instanceof InterruptedIOException
                    && current.getClass().getSimpleName().toLowerCase(Locale.ROOT).contains("timeout")) {
                return true;
            }
            current = current.getCause();
        }
        return false;
    }

    private String extractSafeRootCauseName(Throwable throwable) {
        Set<Throwable> visited = Collections.newSetFromMap(new IdentityHashMap<>());
        Throwable current = throwable;
        Throwable last = throwable;
        while (current != null && visited.add(current)) {
            last = current;
            current = current.getCause();
        }
        return last == null ? "UnknownError" : last.getClass().getSimpleName();
    }

    private String resolveAuthHeaderName() {
        String configured = properties.getAuthHeaderName();
        return configured == null || configured.isBlank() ? "Authorization" : configured.trim();
    }

    private String formatAuthHeaderValue() {
        String rawKey = properties.getApiKey().trim();
        String scheme = properties.getAuthScheme();
        if (scheme == null || scheme.isBlank()) {
            return rawKey;
        }
        return scheme.trim() + " " + rawKey;
    }

    private static String unwrapJsonFence(String content) {
        String trimmed = content.strip();
        int firstLineEnd = trimmed.indexOf('\n');
        if (firstLineEnd < 0 || firstLineEnd >= trimmed.length() - 4
                || !trimmed.substring(0, firstLineEnd).stripTrailing().equals("```json")
                || !trimmed.endsWith("\n```")) {
            return content;
        }
        return trimmed.substring(firstLineEnd + 1, trimmed.length() - 4);
    }

    private String resolveProviderLabel() {
        String configured = properties.getProvider();
        return configured == null || configured.isBlank() ? "openai-compatible" : configured.trim();
    }

    private String sanitizeIdentifier(String value) {
        if (value == null || value.isBlank()) {
            return "none";
        }
        return value.replace('\r', '_').replace('\n', '_').trim();
    }

    private long elapsedMillis(long startNanos) {
        return Math.max(0L, TimeUnit.NANOSECONDS.toMillis(System.nanoTime() - startNanos));
    }
}
