package com.bbagent.agent.step.contract;

import com.bbagent.agent.step.contract.jackson.BankReadFiltersDeserializer;
import com.bbagent.agent.step.contract.validation.NullableNotBlank;
import com.bbagent.agent.step.contract.validation.ValidIsoDate;
import com.fasterxml.jackson.annotation.JsonInclude;
import com.fasterxml.jackson.annotation.JsonProperty;
import tools.jackson.databind.annotation.JsonDeserialize;
import jakarta.validation.constraints.Max;
import jakarta.validation.constraints.Min;
import jakarta.validation.constraints.Pattern;
import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.EqualsAndHashCode;
import lombok.Getter;
import lombok.ToString;

@Getter
@Builder(toBuilder = true)
@AllArgsConstructor
@EqualsAndHashCode
@ToString
@JsonInclude(JsonInclude.Include.NON_NULL)
@JsonDeserialize(using = BankReadFiltersDeserializer.class)
public final class BankReadFilters {

    @NullableNotBlank
    @JsonProperty("account_id")
    private final String accountId;

    @NullableNotBlank
    @JsonProperty("counterparty_id")
    private final String counterpartyId;

    @NullableNotBlank
    @JsonProperty("payment_id")
    private final String paymentId;

    @NullableNotBlank
    @JsonProperty("query")
    private final String query;

    @Pattern(regexp = "^[A-Z]{3}$", message = "must be a 3-letter uppercase ISO currency code")
    @JsonProperty("currency")
    private final String currency;

    @ValidIsoDate
    @JsonProperty("target_date")
    private final String targetDate;

    @Min(value = 1, message = "must be at least 1")
    @Max(value = 365, message = "must be at most 365")
    @JsonProperty("horizon_days")
    private final Integer horizonDays;

    @ValidIsoDate
    @JsonProperty("date_from")
    private final String dateFrom;

    @ValidIsoDate
    @JsonProperty("date_to")
    private final String dateTo;

    @JsonProperty("direction")
    private final TransactionDirection direction;

    @Pattern(regexp = "^\\d+(\\.\\d{1,2})?$", message = "must be a non-negative decimal string")
    @JsonProperty("min_amount")
    private final String minAmount;

    @Pattern(regexp = "^\\d+(\\.\\d{1,2})?$", message = "must be a non-negative decimal string")
    @JsonProperty("max_amount")
    private final String maxAmount;

    @Pattern(regexp = "^\\d+(\\.\\d{1,2})?$", message = "must be a non-negative decimal string")
    @JsonProperty("payment_amount")
    private final String paymentAmount;

    @Min(value = 1, message = "must be at least 1")
    @Max(value = 100, message = "must be at most 100")
    @JsonProperty("limit")
    private final Integer limit;

    @NullableNotBlank
    @JsonProperty("cursor")
    private final String cursor;
}
