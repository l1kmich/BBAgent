package com.bbagent.agent.step.adapter.llm.live;

import lombok.Getter;
import lombok.Setter;
import org.springframework.boot.context.properties.ConfigurationProperties;

import java.time.Duration;
import java.util.ArrayList;
import java.util.List;

@Getter
@Setter
@ConfigurationProperties(prefix = "agent.llm")
public class LiveLlmProperties {

    private String provider = "openai-compatible";
    private String role = "executor";
    private int maxInputUnits = 24000;
    private String baseUrl = "https://openrouter.ai/api/v1";
    private String chatCompletionsPath = "/chat/completions";
    private String model = "qwen/qwen3.5-9b";
    private String apiKey = "";
    private String authHeaderName = "Authorization";
    private String authScheme = "Bearer";
    private long timeoutMs = 30_000L;
    private Long connectTimeoutMs;
    private List<String> allowedHosts = new ArrayList<>(List.of("localhost", "127.0.0.1"));
    private double temperature = 0.1;
    private Integer maxTokens = 1024;
    private String responseFormatType;
    private String httpReferer;
    private String xTitle;
    private boolean allowOpenRouter;
    private boolean syntheticSmokeProfile;

    void setSyntheticSmokeProfile(boolean syntheticSmokeProfile) {
        this.syntheticSmokeProfile = syntheticSmokeProfile;
    }

    public void enableOpenRouter() {
        setBaseUrl("https://openrouter.ai/api/v1");
        setAllowedHosts(List.of("openrouter.ai:443"));
        setChatCompletionsPath("/chat/completions");
        setAuthHeaderName("Authorization");
        setAuthScheme("Bearer");
        setAllowOpenRouter(true);
        setSyntheticSmokeProfile(true);
    }

    public double resolvedTemperature() {
        if (Double.isNaN(temperature) || temperature < 0.0) {
            return 0.0;
        }
        return Math.min(0.1, temperature);
    }

    public Integer resolvedMaxTokens() {
        if (maxTokens == null) {
            return 1024;
        }
        if (maxTokens <= 0 || maxTokens > 4096) {
            throw new IllegalArgumentException("agent.llm.max-tokens must be between 1 and 4096");
        }
        return maxTokens;
    }

    public Duration resolvedReadTimeout() {
        if (timeoutMs <= 0) {
            throw new IllegalArgumentException("agent.llm.timeout-ms must be positive");
        }
        return Duration.ofMillis(timeoutMs);
    }

    public Duration resolvedConnectTimeout() {
        if (connectTimeoutMs == null) {
            return resolvedReadTimeout();
        }
        if (connectTimeoutMs <= 0) {
            throw new IllegalArgumentException("agent.llm.connect-timeout-ms must be positive");
        }
        return Duration.ofMillis(connectTimeoutMs);
    }

    public boolean hasApiKey() {
        return apiKey != null && !apiKey.isBlank();
    }

    @Override
    public String toString() {
        return "LiveLlmProperties["
                + "provider=" + provider
                + ", baseUrl=" + baseUrl
                + ", chatCompletionsPath=" + chatCompletionsPath
                + ", model=" + model
                + ", apiKeyConfigured=" + hasApiKey()
                + ", authHeaderName=" + authHeaderName
                + ", timeoutMs=" + timeoutMs
                + ", connectTimeoutMs=" + connectTimeoutMs
                + ", allowedHosts=" + allowedHosts
                + ", temperature=" + temperature
                + ", responseFormatType=" + responseFormatType
                + "]";
    }
}
