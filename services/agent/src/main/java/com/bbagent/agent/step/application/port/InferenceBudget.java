package com.bbagent.agent.step.application.port;

import java.util.concurrent.TimeUnit;

public final class InferenceBudget implements AutoCloseable {

    private static final ThreadLocal<InferenceBudget> CURRENT = new ThreadLocal<>();

    private final long deadline;
    private long knownUnits;
    private int unmeteredCalls;

    private InferenceBudget(long milliseconds) {
        deadline = System.nanoTime() + TimeUnit.MILLISECONDS.toNanos(milliseconds);
    }

    public static InferenceBudget open(long milliseconds) {
        InferenceBudget budget = new InferenceBudget(milliseconds);
        CURRENT.set(budget);
        return budget;
    }

    public static void startCall(long requiredMilliseconds) {
        InferenceBudget budget = CURRENT.get();
        if (budget == null) {
            return;
        }
        if (budget.deadline - System.nanoTime() < TimeUnit.MILLISECONDS.toNanos(requiredMilliseconds)) {
            throw new LlmTimeoutException("Insufficient time remaining for model call");
        }
        budget.unmeteredCalls++;
    }

    public static void recordUsage(Long input, Long output) {
        InferenceBudget budget = CURRENT.get();
        if (budget != null && input != null && output != null
                && input >= 0 && input <= 35000 && output >= 0 && output <= 35000) {
            budget.knownUnits += input + output;
            budget.unmeteredCalls--;
        }
    }

    public String usageHeader() {
        return unmeteredCalls == 0 ? Long.toString(knownUnits) : "unknown";
    }

    @Override
    public void close() {
        CURRENT.remove();
    }
}
