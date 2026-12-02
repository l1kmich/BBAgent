package com.bbagent.agent.step.adapter.llm.live;

import com.bbagent.agent.step.application.port.LlmUnavailableException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;

import java.net.URI;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

class ContourAllowlistValidatorTest {

    private final ContourAllowlistValidator validator = new ContourAllowlistValidator();

    @Test
    void openRouterRequiresOptInAndHttpsEvenWhenAllowlisted() {
        LiveLlmProperties properties = new LiveLlmProperties();
        properties.setAllowedHosts(List.of("openrouter.ai"));
        properties.setBaseUrl("https://openrouter.ai/api/v1");
        properties.setApiKey("test-credential");
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class)
                .hasMessageContaining("explicit opt-in");

        properties.setAllowOpenRouter(true);
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class)
                .hasMessageContaining("loopback synthetic smoke profile");

        properties.setSyntheticSmokeProfile(true);
        assertThat(validator.validateAndResolve(properties))
                .isEqualTo(URI.create("https://openrouter.ai/api/v1/chat/completions"));
        properties.setBaseUrl("http://openrouter.ai/api/v1");
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class)
                .hasMessageContaining("HTTPS");
    }

    @ParameterizedTest
    @CsvSource({
            "' ', not configured",
            "https://[bad/v1, invalid URI syntax",
            "/v1, must be absolute",
            "https:/v1, valid host"
    })
    void rejectsMalformedBaseUrls(String baseUrl, String reason) {
        LiveLlmProperties properties = new LiveLlmProperties();
        properties.setBaseUrl(baseUrl);
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class)
                .hasMessageContaining(reason);
    }

    @ParameterizedTest
    @CsvSource({
            "' ', no usable entries",
            "https://localhost, Invalid host entry",
            "'[::1', Malformed IPv6 host entry",
            "'[::1]suffix', Malformed IPv6 port entry",
            ":443, Empty host",
            "localhost:0, Port out of range",
            "localhost:no-port, Invalid port"
    })
    void rejectsInvalidAllowlistEntries(String entry, String reason) {
        LiveLlmProperties properties = new LiveLlmProperties();
        properties.setAllowedHosts(List.of(entry));
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class)
                .hasMessageContaining(reason);
    }

    @ParameterizedTest
    @CsvSource({"https://localhost/v1, localhost:443", "http://localhost/v1, localhost:80",
            "http://[::1]/v1, '[::1]'"})
    void acceptsDefaultPortsAndAnExplicitBaseEndpoint(String baseUrl, String allowedHost) {
        LiveLlmProperties properties = new LiveLlmProperties();
        properties.setBaseUrl(baseUrl);
        properties.setAllowedHosts(List.of(allowedHost));
        properties.setChatCompletionsPath("");
        assertThat(validator.validateAndResolve(properties)).isEqualTo(URI.create(baseUrl));
        assertThat(validator.safeEndpointSummary(URI.create(baseUrl + "?version=1"))).isEqualTo(baseUrl);
    }

    @Test
    void resolvesAllowedHostWithTrailingSlashAndDefaultPath() {
        LiveLlmProperties properties = new LiveLlmProperties();
        properties.setBaseUrl("http://localhost:11434/v1/");
        properties.setChatCompletionsPath("/chat/completions");
        properties.setAllowedHosts(List.of("localhost", "127.0.0.1"));

        URI resolved = validator.validateAndResolve(properties);

        assertThat(resolved.toString()).isEqualTo("http://localhost:11434/v1/chat/completions");
        assertThat(validator.safeEndpointSummary(resolved)).isEqualTo("http://localhost:11434/v1/chat/completions");
    }

    @Test
    void supportsCaseInsensitiveHostAndIpv6Literals() {
        LiveLlmProperties properties = new LiveLlmProperties();
        properties.setBaseUrl("HTTPS://LLM.CONTOUR.INTERNAL:8443/gateway");
        properties.setChatCompletionsPath("v1/chat/completions");
        properties.setAllowedHosts(List.of("llm.contour.internal"));

        URI resolved = validator.validateAndResolve(properties);
        assertThat(resolved.toString()).isEqualTo("HTTPS://LLM.CONTOUR.INTERNAL:8443/gateway/v1/chat/completions");

        LiveLlmProperties ipv6Properties = new LiveLlmProperties();
        ipv6Properties.setBaseUrl("http://[::1]:11434/v1");
        ipv6Properties.setChatCompletionsPath("/chat/completions");
        ipv6Properties.setAllowedHosts(List.of("[::1]:11434"));

        URI ipv6Resolved = validator.validateAndResolve(ipv6Properties);
        assertThat(ipv6Resolved.toString()).isEqualTo("http://[::1]:11434/v1/chat/completions");
    }

    @Test
    void enforcesHostAndPortWhenAllowlistIncludesPort() {
        LiveLlmProperties properties = new LiveLlmProperties();
        properties.setBaseUrl("http://localhost:11434/v1");
        properties.setAllowedHosts(List.of("localhost:11434"));

        assertThat(validator.validateAndResolve(properties).toString())
                .isEqualTo("http://localhost:11434/v1/chat/completions");

        properties.setBaseUrl("http://localhost:9999/v1");
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class);
    }

    @Test
    void rejectsDisallowedExternalAndLookalikeHosts() {
        LiveLlmProperties properties = new LiveLlmProperties();
        properties.setAllowedHosts(List.of("localhost", "127.0.0.1"));

        properties.setBaseUrl("https://api.openai.com/v1");
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class)
                .hasMessageContaining("allowed-hosts");

        properties.setBaseUrl("http://127.0.0.1.nip.io/v1");
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class);
    }

    @Test
    void failsClosedWhenAllowlistEmptyOrContainsWildcards() {
        LiveLlmProperties properties = new LiveLlmProperties();
        properties.setBaseUrl("http://localhost:11434/v1");

        properties.setAllowedHosts(List.of());
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class);

        properties.setAllowedHosts(List.of("*"));
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class);

        properties.setAllowedHosts(List.of("*.contour.internal"));
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class);
    }

    @Test
    void rejectsUserinfoFragmentDisallowedSchemeMetadataIpAndPathInjection() {
        LiveLlmProperties properties = new LiveLlmProperties();
        properties.setAllowedHosts(List.of("localhost", "169.254.169.254"));

        properties.setBaseUrl("http://localhost@evil.com/v1");
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class);

        properties.setBaseUrl("file:///etc/passwd");
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class);

        properties.setBaseUrl("http://169.254.169.254/latest/meta-data");
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class);

        properties.setBaseUrl("http://localhost:11434/v1#frag");
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class);

        properties.setBaseUrl("http://localhost:11434/v1");
        properties.setChatCompletionsPath("https://evil.com/steal");
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class);

        properties.setChatCompletionsPath("//evil.com/steal");
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class);

        properties.setChatCompletionsPath("@evil.com/steal");
        assertThatThrownBy(() -> validator.validateAndResolve(properties))
                .isInstanceOf(LlmUnavailableException.class);
    }

    @Test
    void safeEndpointSummaryStripsQueryParameters() {
        URI uriWithQuery = URI.create("https://llm.contour.local:8443/openai/chat/completions?api-version=2024-02-01");
        assertThat(validator.safeEndpointSummary(uriWithQuery))
                .isEqualTo("https://llm.contour.local:8443/openai/chat/completions");
    }
}
