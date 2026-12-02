package com.bbagent.agent.step.application.context;

import tools.jackson.databind.JsonNode;
import tools.jackson.databind.node.ArrayNode;
import tools.jackson.databind.node.JsonNodeFactory;
import tools.jackson.databind.node.NullNode;
import tools.jackson.databind.node.ObjectNode;
import tools.jackson.databind.node.StringNode;

import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;

public final class SecretScrubber {

    private static final String REDACTED_PLACEHOLDER = "[EXCLUDED]";

    private static final Set<String> EXACT_SECRET_KEYS = Set.of(
            "otp",
            "otp_code",
            "otp_token",
            "sms_code",
            "sms_token",
            "one_time_token",
            "one_time_password",
            "confirm_token",
            "confirm_token_hash",
            "confirmation_token",
            "bank_key",
            "bank_api_key",
            "bank_secret",
            "api_key",
            "x_api_key",
            "secret",
            "secret_key",
            "client_secret",
            "signing_key",
            "encryption_key",
            "private_key",
            "private_key_pem",
            "signature",
            "hmac_signature",
            "pin",
            "pin_code",
            "cvv",
            "cvc",
            "cvv2",
            "cvc2",
            "card_security_code",
            "password",
            "passphrase",
            "authorization",
            "auth_token",
            "access_token",
            "refresh_token",
            "service_token",
            "session_token",
            "bearer_token",
            "jwt",
            "x_service_token",
            "credentials"
    );

    private static final Set<String> SECRET_SEGMENTS = Set.of(
            "otp",
            "secret",
            "password",
            "passphrase",
            "signature",
            "pin",
            "cvv",
            "cvc",
            "jwt",
            "credentials",
            "authorization"
    );

    private static final Set<String> SECRET_SUFFIXES = Set.of(
            "_api_key",
            "_bank_key",
            "_private_key",
            "_secret_key",
            "_signing_key",
            "_encryption_key",
            "_sms_code",
            "_one_time_token",
            "_confirm_token",
            "_confirm_token_hash",
            "_auth_token",
            "_access_token",
            "_refresh_token",
            "_service_token",
            "_session_token",
            "_bearer_token"
    );

    private static final Pattern CAMEL_BOUNDARY_FIRST = Pattern.compile("([a-z0-9])([A-Z])");
    private static final Pattern CAMEL_BOUNDARY_SECOND = Pattern.compile("([A-Z]+)([A-Z][a-z])");
    private static final Pattern NON_ALPHANUMERIC = Pattern.compile("[^a-zA-Z0-9]+");

    private static final Pattern PEM_PRIVATE_KEY_PATTERN = Pattern.compile(
            "(?s)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----"
    );
    private static final Pattern BEARER_TOKEN_PATTERN = Pattern.compile(
            "(?i)(?<![a-zA-Z0-9])Bearer\\s+[A-Za-z0-9._\\-+/=]{8,}"
    );
    private static final Pattern STANDALONE_SECRET_PATTERN = Pattern.compile(
            "(?i)\\b(?:sk-[a-z0-9_-]{10,}|SYNTH_SECRET_[a-z0-9_-]+)"
    );
    private static final Pattern INLINE_SECRET_PATTERN = Pattern.compile(
            "(?i)(?<![a-zA-Z0-9])"
                    + "(?:(?:[a-z0-9_]*_)?"
                    + "(?:otp_?code|otp_?token|otp"
                    + "|sms_?code|sms_?token"
                    + "|one_?time_?token|one_?time_?password"
                    + "|confirm_?token_?hash|confirm_?token|confirmation_?token"
                    + "|bank_?api_?key|bank_?key|bank_?secret"
                    + "|api_?key|private_?key|secret_?key|signing_?key|encryption_?key|secret"
                    + "|hmac_?signature|signature|password|passphrase|authorization"
                    + "|service_?token|access_?token|refresh_?token|session_?token|bearer_?token|auth_?token|jwt"
                    + "|pin_?code|pin)"
                    + "(?:_[a-z0-9_]+)?)"
                    + "\\s*[:=]\\s*(?:\"[^\"]*\"|'[^']*'|[^\\s,;}\\]\\)]+)"
    );
    private static final Pattern SPOKEN_SECRET_PATTERN = Pattern.compile(
            "(?iuU)\\b(?:CVV2?|CVC2?|ПИН(?:[\\h-]*код)?|(?:СМС|SMS)[\\h-]*код"
                    + "|код\\h+из\\h+(?:СМС|SMS))\\h*[:=№#]?\\h*(?:\\d[\\h-]?){2,7}\\d\\b");

    public JsonNode scrubNode(JsonNode node) {
        if (node == null || node.isNull()) {
            return NullNode.getInstance();
        }
        if (node.isObject()) {
            ObjectNode sanitized = JsonNodeFactory.instance.objectNode();
            for (Map.Entry<String, JsonNode> entry : node.properties()) {
                if (!isSecretKey(entry.getKey())) {
                    sanitized.set(entry.getKey(), scrubNode(entry.getValue()));
                }
            }
            return sanitized;
        }
        if (node.isArray()) {
            ArrayNode sanitized = JsonNodeFactory.instance.arrayNode(node.size());
            for (JsonNode element : node) {
                sanitized.add(scrubNode(element));
            }
            return sanitized;
        }
        if (node.isTextual()) {
            return StringNode.valueOf(scrubText(node.asText()));
        }
        return node;
    }

    public boolean isSecretKey(String rawKey) {
        if (rawKey == null || rawKey.isBlank()) {
            return false;
        }
        String normalized = normalizeKey(rawKey);
        if (normalized.isEmpty()) {
            return false;
        }
        if (EXACT_SECRET_KEYS.contains(normalized)) {
            return true;
        }
        for (String suffix : SECRET_SUFFIXES) {
            if (normalized.endsWith(suffix)) {
                return true;
            }
        }
        String[] segments = normalized.split("_");
        for (String segment : segments) {
            if (SECRET_SEGMENTS.contains(segment)) {
                return true;
            }
        }
        return false;
    }

    public String scrubText(String text) {
        if (text == null || text.isEmpty()) {
            return text;
        }
        String scrubbed = PEM_PRIVATE_KEY_PATTERN.matcher(text).replaceAll(REDACTED_PLACEHOLDER);
        scrubbed = BEARER_TOKEN_PATTERN.matcher(scrubbed).replaceAll(REDACTED_PLACEHOLDER);
        scrubbed = STANDALONE_SECRET_PATTERN.matcher(scrubbed).replaceAll(REDACTED_PLACEHOLDER);
        scrubbed = INLINE_SECRET_PATTERN.matcher(scrubbed).replaceAll(REDACTED_PLACEHOLDER);
        return SPOKEN_SECRET_PATTERN.matcher(scrubbed).replaceAll(REDACTED_PLACEHOLDER);
    }

    private String normalizeKey(String rawKey) {
        String step1 = CAMEL_BOUNDARY_FIRST.matcher(rawKey).replaceAll("$1_$2");
        String step2 = CAMEL_BOUNDARY_SECOND.matcher(step1).replaceAll("$1_$2");
        String underscored = NON_ALPHANUMERIC.matcher(step2).replaceAll("_").toLowerCase(Locale.ROOT);
        int start = 0;
        int end = underscored.length();
        while (start < end && underscored.charAt(start) == '_') {
            start++;
        }
        while (end > start && underscored.charAt(end - 1) == '_') {
            end--;
        }
        return underscored.substring(start, end);
    }
}
