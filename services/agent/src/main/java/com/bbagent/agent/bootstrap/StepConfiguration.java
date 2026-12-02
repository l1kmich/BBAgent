package com.bbagent.agent.bootstrap;

import com.bbagent.agent.step.application.StepDecisionValidator;
import com.bbagent.agent.step.application.PublicationGate;
import com.bbagent.agent.step.application.StepService;
import com.bbagent.agent.step.adapter.llm.live.LiveLlmClient;
import com.bbagent.agent.step.adapter.llm.live.LiveLlmProperties;
import com.bbagent.agent.step.application.context.PiiTokenizer;
import com.bbagent.agent.step.application.context.PromptContextBuilder;
import com.bbagent.agent.step.application.port.LlmClient;
import jakarta.validation.Validator;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import tools.jackson.databind.ObjectMapper;

@Configuration(proxyBeanMethods = false)
class StepConfiguration {

    @Bean
    PiiTokenizer piiTokenizer() {
        return new PiiTokenizer();
    }

    @Bean
    StepService stepService(
            PromptContextBuilder prompts,
            LlmClient llm,
            StepDecisionValidator decisions,
            PiiTokenizer piiTokenizer,
            ObjectMapper mapper,
            LiveLlmProperties executor,
            @Value("${agent.publication.enabled:false}") boolean guarded,
            @Value("${agent.verifier.mode:OFF}") PublicationGate.Mode mode,
            @Value("${agent.verifier.model:}") String verifierModel,
            @Value("${agent.verifier.timeout-ms:8000}") long verifierTimeout
    ) {
        if (!guarded) {
            return new StepService(prompts, llm, decisions, piiTokenizer);
        }
        LlmClient verifier = null;
        if (mode != PublicationGate.Mode.OFF && "openrouter".equalsIgnoreCase(executor.getProvider())) {
            if (verifierModel.isBlank() || verifierModel.equalsIgnoreCase(executor.getModel())) {
                throw new IllegalArgumentException("The verifier requires a separate configured model");
            }
            LiveLlmProperties properties = new LiveLlmProperties();
            properties.setProvider("openrouter");
            properties.setRole("verifier");
            properties.enableOpenRouter();
            properties.setApiKey(executor.getApiKey());
            properties.setModel(verifierModel);
            properties.setTemperature(0);
            properties.setTimeoutMs(verifierTimeout);
            properties.setMaxTokens(512);
            properties.setMaxInputUnits(6300);
            properties.setResponseFormatType("json_schema");
            verifier = LiveLlmClient.create(properties, mapper);
        }
        return new StepService(prompts, llm, decisions, piiTokenizer, new PublicationGate(mapper, verifier, mode));
    }

    @Bean
    PromptContextBuilder promptContextBuilder(
            ObjectMapper mapper,
            @Value("${agent.llm.provider:openai-compatible}") String provider
    ) {
        return new PromptContextBuilder(mapper, !"fake".equalsIgnoreCase(provider.trim()));
    }

    @Bean
    StepDecisionValidator stepDecisionValidator(ObjectMapper mapper, Validator validator) {
        return new StepDecisionValidator(mapper, validator);
    }
}
