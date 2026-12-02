package com.bbagent.agent.step.adapter.llm.live;

import com.bbagent.agent.step.application.port.LlmUnavailableException;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.List;
import java.util.Locale;
import java.util.Objects;
import java.util.Set;

public class ContourAllowlistValidator {

    private static final Set<String> ALLOWED_SCHEMES = Set.of("http", "https");
    private static final String LINK_LOCAL_METADATA_IP = "169.254.169.254";

    public URI validateAndResolve(LiveLlmProperties properties) {
        Objects.requireNonNull(properties, "properties must not be null");
        URI baseUri = parseValidBaseUri(properties.getBaseUrl());
        validateUriAgainstAllowlist(baseUri, properties.getAllowedHosts());

        URI resolvedUri = combinePath(baseUri, properties.getChatCompletionsPath());
        validateUriAgainstAllowlist(resolvedUri, properties.getAllowedHosts());
        if (isOpenRouter(resolvedUri)
                && (!properties.isSyntheticSmokeProfile() || !properties.isAllowOpenRouter()
                || !properties.hasApiKey() || !"https".equalsIgnoreCase(resolvedUri.getScheme())
                || effectivePort(resolvedUri) != 443 || !"openrouter.ai".equalsIgnoreCase(resolvedUri.getHost())
                || !"/api/v1/chat/completions".equals(resolvedUri.getPath()) || resolvedUri.getRawQuery() != null)) {
            throw new LlmUnavailableException("OpenRouter requires the loopback synthetic smoke profile, explicit opt-in, credentials and its HTTPS endpoint");
        }
        return resolvedUri;
    }

    static boolean isOpenRouter(URI uri) {
        String host = uri.getHost().toLowerCase(Locale.ROOT);
        if (host.endsWith(".")) {
            host = host.substring(0, host.length() - 1);
        }
        return host.equals("openrouter.ai") || host.endsWith(".openrouter.ai");
    }

    public String safeEndpointSummary(URI uri) {
        if (uri == null) {
            return "<unknown>";
        }
        String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
        String host = uri.getHost() == null ? "" : uri.getHost();
        int port = uri.getPort();
        String path = uri.getRawPath() == null ? "" : uri.getRawPath();
        if (port > 0) {
            return scheme + "://" + host + ":" + port + path;
        }
        return scheme + "://" + host + path;
    }

    private URI parseValidBaseUri(String rawBaseUrl) {
        if (rawBaseUrl == null || rawBaseUrl.isBlank()) {
            throw new LlmUnavailableException("LLM contour base-url is not configured");
        }
        URI uri;
        try {
            uri = new URI(rawBaseUrl.trim());
        } catch (URISyntaxException ex) {
            throw new LlmUnavailableException("LLM contour base-url has invalid URI syntax");
        }
        if (!uri.isAbsolute()) {
            throw new LlmUnavailableException("LLM contour base-url must be absolute");
        }
        validateCoreUriSafety(uri);
        return uri;
    }

    private URI combinePath(URI baseUri, String chatCompletionsPath) {
        if (chatCompletionsPath == null || chatCompletionsPath.isBlank()) {
            return baseUri;
        }
        String trimmedPath = chatCompletionsPath.trim();
        if (trimmedPath.contains("://")
                || trimmedPath.startsWith("//")
                || trimmedPath.contains("@")
                || trimmedPath.contains("#")
                || trimmedPath.contains("?")) {
            throw new LlmUnavailableException("LLM contour chat-completions-path contains disallowed URI authority or query syntax");
        }
        String basePath = baseUri.getRawPath() == null ? "" : baseUri.getRawPath();
        while (basePath.endsWith("/")) {
            basePath = basePath.substring(0, basePath.length() - 1);
        }
        String normalizedSegment = trimmedPath.startsWith("/") ? trimmedPath : "/" + trimmedPath;
        String combinedPath = basePath + normalizedSegment;
        try {
            URI combined = new URI(
                    baseUri.getScheme(),
                    null,
                    baseUri.getHost(),
                    baseUri.getPort(),
                    combinedPath,
                    baseUri.getQuery(),
                    null
            );
            validateCoreUriSafety(combined);
            return combined;
        } catch (URISyntaxException ex) {
            throw new LlmUnavailableException("Failed to build safe contour endpoint URI");
        }
    }

    private void validateCoreUriSafety(URI uri) {
        String scheme = uri.getScheme();
        if (scheme == null || !ALLOWED_SCHEMES.contains(scheme.toLowerCase(Locale.ROOT))) {
            throw new LlmUnavailableException("LLM contour URL scheme is not permitted");
        }
        if (uri.getRawUserInfo() != null) {
            throw new LlmUnavailableException("LLM contour URL must not contain userinfo");
        }
        if (uri.getRawFragment() != null) {
            throw new LlmUnavailableException("LLM contour URL must not contain a fragment");
        }
        String host = uri.getHost();
        if (host == null || host.isBlank()) {
            throw new LlmUnavailableException("LLM contour URL must contain a valid host");
        }
        if (LINK_LOCAL_METADATA_IP.equals(normalizeHost(host))) {
            throw new LlmUnavailableException("LLM contour host is blocked by SSRF policy");
        }
    }

    private void validateUriAgainstAllowlist(URI uri, List<String> allowedHosts) {
        validateCoreUriSafety(uri);
        if (allowedHosts == null || allowedHosts.isEmpty()) {
            throw new LlmUnavailableException("LLM contour host allowlist is empty; blocking outbound request");
        }
        String targetHost = normalizeHost(uri.getHost());
        int targetPort = effectivePort(uri);

        boolean matched = false;
        boolean hasValidEntry = false;
        for (String rawEntry : allowedHosts) {
            if (rawEntry == null || rawEntry.isBlank()) {
                continue;
            }
            AllowedHostRule rule = parseAllowedHostRule(rawEntry);
            hasValidEntry = true;
            if (rule.matches(targetHost, targetPort)) {
                matched = true;
            }
        }
        if (!hasValidEntry) {
            throw new LlmUnavailableException("LLM contour host allowlist contains no usable entries");
        }
        if (!matched) {
            throw new LlmUnavailableException("LLM contour host '" + targetHost + "' is not in allowed-hosts allowlist");
        }
    }

    private AllowedHostRule parseAllowedHostRule(String rawEntry) {
        String trimmed = rawEntry.trim();
        if ("*".equals(trimmed) || trimmed.contains("*")) {
            throw new LlmUnavailableException("Wildcard entries are not permitted in LLM contour allowed-hosts");
        }
        if (trimmed.contains("://") || trimmed.contains("/") || trimmed.contains("@")) {
            throw new LlmUnavailableException("Invalid host entry in LLM contour allowed-hosts");
        }
        if (trimmed.startsWith("[")) {
            int closingBracket = trimmed.indexOf(']');
            if (closingBracket <= 1) {
                throw new LlmUnavailableException("Malformed IPv6 host entry in LLM contour allowed-hosts");
            }
            String ipv6Host = normalizeHost(trimmed.substring(1, closingBracket));
            String remainder = trimmed.substring(closingBracket + 1);
            if (remainder.isEmpty()) {
                return new AllowedHostRule(ipv6Host, null);
            }
            if (!remainder.startsWith(":")) {
                throw new LlmUnavailableException("Malformed IPv6 port entry in LLM contour allowed-hosts");
            }
            return new AllowedHostRule(ipv6Host, parsePort(remainder.substring(1)));
        }

        int firstColon = trimmed.indexOf(':');
        int lastColon = trimmed.lastIndexOf(':');
        if (firstColon != -1 && firstColon == lastColon) {
            String hostPart = normalizeHost(trimmed.substring(0, firstColon));
            Integer portPart = parsePort(trimmed.substring(firstColon + 1));
            if (hostPart.isEmpty()) {
                throw new LlmUnavailableException("Empty host in LLM contour allowed-hosts entry");
            }
            return new AllowedHostRule(hostPart, portPart);
        }
        return new AllowedHostRule(normalizeHost(trimmed), null);
    }

    private Integer parsePort(String rawPort) {
        try {
            int port = Integer.parseInt(rawPort);
            if (port < 1 || port > 65535) {
                throw new LlmUnavailableException("Port out of range in LLM contour allowed-hosts");
            }
            return port;
        } catch (NumberFormatException ex) {
            throw new LlmUnavailableException("Invalid port in LLM contour allowed-hosts");
        }
    }

    private int effectivePort(URI uri) {
        if (uri.getPort() > 0) {
            return uri.getPort();
        }
        return "https".equalsIgnoreCase(uri.getScheme()) ? 443 : 80;
    }

    private String normalizeHost(String host) {
        String lower = host.trim().toLowerCase(Locale.ROOT);
        if (lower.startsWith("[") && lower.endsWith("]") && lower.length() > 2) {
            return lower.substring(1, lower.length() - 1);
        }
        return lower;
    }

    private record AllowedHostRule(String host, Integer port) {

        boolean matches(String targetHost, int targetPort) {
            if (!host.equals(targetHost)) {
                return false;
            }
            return port == null || port == targetPort;
        }
    }
}
