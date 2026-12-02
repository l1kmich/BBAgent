package com.bbagent.agent.step.adapter.http;

import com.bbagent.agent.step.application.port.InferenceBudget;

import com.bbagent.agent.step.contract.ActionType;
import com.bbagent.agent.step.contract.ErrorCode;
import com.bbagent.agent.step.contract.ErrorDetail;
import com.bbagent.agent.step.contract.ErrorResponse;
import com.bbagent.agent.step.contract.StepRequest;
import com.bbagent.agent.step.contract.validation.AllowedAction;
import com.bbagent.agent.step.contract.validation.SupportedSchemaVersion;
import com.bbagent.agent.step.contract.validation.ValidTraceIdValidator;
import com.bbagent.agent.step.application.port.LlmInvalidResponseException;
import com.bbagent.agent.step.application.port.LlmTimeoutException;
import com.bbagent.agent.step.application.port.LlmUnavailableException;
import com.bbagent.agent.step.application.StepService;
import tools.jackson.core.JacksonException;
import tools.jackson.databind.DeserializationFeature;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.ObjectMapper;
import tools.jackson.databind.exc.UnrecognizedPropertyException;
import jakarta.validation.ConstraintViolation;
import jakarta.validation.Validator;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;

@Slf4j
@RestController
final class StepController {

    private final ObjectMapper mapper;
    private final Validator validator;
    private final StepService steps;
    private final byte[] serviceToken;
    private final ValidTraceIdValidator traceIds = new ValidTraceIdValidator();

    StepController(ObjectMapper mapper, Validator validator, StepService steps,
                   @Value("${agent.security.service-token}") String serviceToken) {
        this.mapper = mapper;
        this.validator = validator;
        this.steps = steps;
        this.serviceToken = serviceToken.getBytes(StandardCharsets.UTF_8);
    }

    @GetMapping(value = "/health", produces = MediaType.APPLICATION_JSON_VALUE)
    Map<String, String> health() {
        return Map.of("status", "ok");
    }

    @PostMapping(value = "/steps", produces = MediaType.APPLICATION_JSON_VALUE)
    ResponseEntity<?> step(@RequestHeader(name = "X-Service-Token", required = false) String token,
                           @RequestHeader(name = "X-Trace-Id", required = false) String traceHeader,
                           @RequestHeader(name = "X-Step-Timeout-Ms", defaultValue = "120000") long timeoutMs,
                           @RequestHeader(name = "Content-Type", required = false) MediaType contentType,
                           @RequestBody(required = false) byte[] body) {
        if (token == null || token.isBlank()) {
            return error(HttpStatus.UNAUTHORIZED, ErrorCode.AUTH_MISSING_CREDENTIALS, "Service credentials required",
                    traceId(null, traceHeader), null);
        }
        if (serviceToken.length == 0 || !MessageDigest.isEqual(serviceToken, token.getBytes(StandardCharsets.UTF_8))) {
            return error(HttpStatus.UNAUTHORIZED, ErrorCode.AUTH_INVALID_CREDENTIALS, "Invalid service credentials",
                    traceId(null, traceHeader), null);
        }
        JsonNode input = null;
        if (body != null && contentType != null && MediaType.APPLICATION_JSON.includes(contentType)) {
            try {
                input = mapper.reader().with(DeserializationFeature.FAIL_ON_TRAILING_TOKENS,
                        DeserializationFeature.FAIL_ON_READING_DUP_TREE_KEY).readTree(body);
            } catch (JacksonException ex) {
                return malformedRequest(traceHeader);
            }
        }
        if (input == null || !input.isObject()) {
            return malformedRequest(traceHeader);
        }

        String traceId = traceId(text(input, "trace_id"), traceHeader);
        String stepId = text(input, "step_id");
        if (stepId != null && !traceIds.isValid(stepId, null)) {
            stepId = null;
        }
        StepRequest request;
        try {
            request = mapper.treeToValue(input, StepRequest.class);
        } catch (UnrecognizedPropertyException ex) {
            return error(HttpStatus.BAD_REQUEST, ErrorCode.UNKNOWN_FIELD, "Unknown request field", traceId, stepId);
        } catch (JacksonException ex) {
            return error(HttpStatus.BAD_REQUEST, ErrorCode.VALIDATION_ERROR, "Invalid request field", traceId, stepId);
        }

        Set<ConstraintViolation<StepRequest>> violations = validator.validate(request);
        if (!violations.isEmpty()) {
            ErrorCode code = invalidRequestCode(violations);
            List<ErrorDetail> details = switch (code) {
                case UNSUPPORTED_SCHEMA_VERSION -> List.of(new ErrorDetail("schema_version", "must equal 1"));
                case INVALID_ALLOWED_ACTION -> List.of(new ErrorDetail("allowed_actions", "unsupported action"));
                default -> violations.stream()
                        .map(violation -> violation.getPropertyPath().toString()
                                .replaceAll("([a-z])([A-Z])", "$1_$2").toLowerCase(Locale.ROOT))
                        .distinct().sorted()
                        .map(field -> new ErrorDetail(field, "invalid field value"))
                        .toList();
            };
            return ResponseEntity.badRequest().body(ErrorResponse.of(code, "Invalid step request", traceId, stepId, details));
        }

        try (InferenceBudget budget = InferenceBudget.open(Math.clamp(timeoutMs, 1, 120000))) {
            var decision = steps.decide(request);
            return ResponseEntity.ok().header("X-Model-Units", budget.usageHeader()).body(decision);
        } catch (LlmInvalidResponseException ex) {
            List<ErrorDetail> details = ex.getDetails().stream()
                    .map(detail -> new ErrorDetail(detail.field(), detail.reason()))
                    .toList();
            log.warn("Model decision rejected traceId={} stepId={} reasons={}", traceId, stepId,
                    ex.getDetails().stream().map(detail -> detail.reason()).distinct().toList());
            return ResponseEntity.status(HttpStatus.BAD_GATEWAY).body(ErrorResponse.of(
                    ErrorCode.INVALID_MODEL_OUTPUT, "Invalid model decision", traceId, stepId, details));
        } catch (LlmUnavailableException ex) {
            return error(HttpStatus.SERVICE_UNAVAILABLE, ErrorCode.MODEL_UNAVAILABLE, "Model unavailable", traceId, stepId);
        } catch (LlmTimeoutException ex) {
            return error(HttpStatus.GATEWAY_TIMEOUT, ErrorCode.MODEL_TIMEOUT, "Model timed out", traceId, stepId);
        } catch (RuntimeException ex) {
            log.error("Step processing failed traceId={} type={}", traceId, ex.getClass().getSimpleName());
            return error(HttpStatus.INTERNAL_SERVER_ERROR, ErrorCode.INTERNAL_ERROR, "Step processing failed", traceId, stepId);
        }
    }

    private ErrorCode invalidRequestCode(Set<ConstraintViolation<StepRequest>> violations) {
        if (violations.stream().anyMatch(violation ->
                violation.getConstraintDescriptor().getAnnotation() instanceof AllowedAction)) {
            return ErrorCode.INVALID_ALLOWED_ACTION;
        }
        if (violations.stream().anyMatch(violation ->
                violation.getConstraintDescriptor().getAnnotation() instanceof SupportedSchemaVersion)) {
            return ErrorCode.UNSUPPORTED_SCHEMA_VERSION;
        }
        return ErrorCode.VALIDATION_ERROR;
    }

    private ResponseEntity<ErrorResponse> malformedRequest(String traceHeader) {
        return error(HttpStatus.BAD_REQUEST, ErrorCode.MALFORMED_JSON, "Expected one JSON object",
                traceId(null, traceHeader), null);
    }

    private ResponseEntity<ErrorResponse> error(HttpStatus status, ErrorCode code, String message,
                                                String traceId, String stepId) {
        return ResponseEntity.status(status).body(ErrorResponse.of(code, message, traceId, stepId));
    }

    private String traceId(String bodyTraceId, String headerTraceId) {
        if (bodyTraceId != null && traceIds.isValid(bodyTraceId, null)) {
            return bodyTraceId;
        }
        if (headerTraceId != null && traceIds.isValid(headerTraceId, null)) {
            return headerTraceId;
        }
        return "gen-" + UUID.randomUUID();
    }

    private String text(JsonNode input, String field) {
        JsonNode value = input.get(field);
        return value != null && value.isTextual() ? value.textValue() : null;
    }
}
