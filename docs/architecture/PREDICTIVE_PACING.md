# Predictive Pacing Engine
## SmartDialer — Mathematical Formulation, EWMA Model & Worked Scenarios

**Document Version:** 1.0.0 (DRAFT — ARCHITECTURE PLANNING)  
**Date:** 2026-11-24  

---

## 1. Mathematical Formulation & Pacing Model

The `PredictivePacingEngine` calculates the optimal number of outbound calls to launch such that agents become engaged as soon as they become free, while strictly bounding the probability of an unanswered agent pool (call abandonment).

### 1.1 Input Variables
- $A_a$: Available (currently idle) collections agents.
- $A_c$: Connected agents currently on active calls.
- $C_r$: Calls currently in `RINGING` state in the telecom network.
- $\hat{R}_{\text{ans}}$: Exponentially Weighted Moving Average (EWMA) of recent answer rates ($0 < \hat{R}_{\text{ans}} \le 1.0$).
- $\bar{T}_{\text{talk}}$: EWMA of average agent talk time in seconds.
- $T_{\text{ring}}$: Expected time for dial, setup, and ringback ($\approx 25$ seconds).
- $L_{\text{provider}}$: Telecom provider round-trip setup latency (ms).
- $E_{\text{rate}}$: Telecom provider failure/error rate.
- $M_{\text{campaign}}$: Campaign maximum concurrent call limit.

---

## 2. Algorithm Step-by-Step

### Step 1: Real-Time Parameter Smoothing (EWMA)
After each call completion, parameters are smoothed with $\alpha = 0.3$:
$$\hat{R}_{\text{ans}}^{(t)} = 0.3 \cdot R_{\text{obs}} + 0.7 \cdot \hat{R}_{\text{ans}}^{(t-1)}$$
$$\bar{T}_{\text{talk}}^{(t)} = 0.3 \cdot T_{\text{obs}} + 0.7 \cdot \bar{T}_{\text{talk}}^{(t-1)}$$

### Step 2: Agent Turnover Estimation
During the $T_{\text{ring}}$ seconds while a newly initiated call is ringing, a fraction of currently busy agents are expected to complete their calls:
$$\text{Expected Freed Agents} = A_c \times \left( \frac{T_{\text{ring}}}{\bar{T}_{\text{talk}}} \right) \times 0.75$$
*(A 25% conservative haircut is applied to protect against long-tail call distributions).*

### Step 3: Net Available Capacity
$$\text{Total Expected Capacity} = A_a + \text{Expected Freed Agents}$$
$$\text{Pending Answers In-Flight} = C_r \times \hat{R}_{\text{ans}}$$
$$\text{Net Available Capacity} = \max\left(0, \; \text{Total Expected Capacity} - \text{Pending Answers In-Flight}\right)$$

### Step 4: Raw Proposed Calls
$$\text{Raw Proposed Calls} = \frac{\text{Net Available Capacity}}{\hat{R}_{\text{ans}}}$$

### Step 5: Safety, Latency, and Confidence Factors
$$\text{Final Proposed Calls} = \lfloor \text{Raw Proposed} \times S_{\text{margin}} \times F_{\text{latency}} \times F_{\text{abandon}} \times C_{\text{sample}} \rfloor$$

Where:
- $S_{\text{margin}} = 0.85$ (15% mandatory safety margin).
- $F_{\text{latency}} = 1.0$ if $L_{\text{provider}} \le 500$ms; $0.75$ if $500\text{ms} < L \le 1000$ms; $0.50$ if $> 1000$ms.
- $F_{\text{abandon}} = 0.90$ if target abandonment $\le 3\%$; else $1.0$.
- $C_{\text{sample}} = 0.65$ (<10 calls), $0.80$ (10–49 calls), $0.90$ (50–199 calls), $0.98$ ($\ge 200$ calls).

### Step 6: Hard Bounds & Emergency Cutoffs
1. **Provider Outage:** If $E_{\text{rate}} > 0.25$, return **0 calls** immediately.
2. **Campaign Headroom Limit:** $\text{Proposed} \le M_{\text{campaign}} - (C_r + A_c)$.
3. **Overdial Multiplier Cap:** $\text{Proposed} \le A_a \times 3.0$.

---

## 3. Worked Numerical Scenarios

### Scenario A: Low Answer Rate (20%), Long Talk Time (120s)
- **Inputs:** $A_a = 10$, $A_c = 20$, $C_r = 5$, $\hat{R}_{\text{ans}} = 0.20$, $\bar{T}_{\text{talk}} = 120$s, $T_{\text{ring}} = 25$s.
- **Turnover:** $\text{Freed} = 20 \times (25 / 120) \times 0.75 = 3.125$ agents.
- **Total Capacity:** $10 + 3.125 = 13.125$ agents.
- **Pending Answers:** $5 \times 0.20 = 1.0$.
- **Net Capacity:** $13.125 - 1.0 = 12.125$ agents.
- **Raw Proposed:** $12.125 / 0.20 = 60.625$ calls.
- **Safety Factors ($C_{\text{sample}}=0.90, S_{\text{margin}}=0.85, F_{\text{latency}}=1.0, F_{\text{abandon}}=0.90$):**
  $$\text{Final Proposed} = \lfloor 60.625 \times 0.85 \times 1.0 \times 0.90 \times 0.90 \rfloor = \lfloor 41.73 \rfloor = \mathbf{41 \text{ calls}}$$
- *Reasoning:* Low answer rate allows aggressive overdialing (41 calls across 13 effective agent capacity) to keep agents from sitting idle.

### Scenario B: Medium Answer Rate (50%), Moderate Talk Time (90s)
- **Inputs:** $A_a = 10$, $A_c = 20$, $C_r = 5$, $\hat{R}_{\text{ans}} = 0.50$, $\bar{T}_{\text{talk}} = 90$s.
- **Turnover:** $\text{Freed} = 20 \times (25 / 90) \times 0.75 = 4.16$ agents.
- **Total Capacity:** $10 + 4.16 = 14.16$ agents.
- **Pending Answers:** $5 \times 0.50 = 2.5$.
- **Net Capacity:** $14.16 - 2.5 = 11.66$ agents.
- **Raw Proposed:** $11.66 / 0.50 = 23.33$ calls.
- **Final Proposed:** $\lfloor 23.33 \times 0.85 \times 1.0 \times 0.90 \times 0.90 \rfloor = \lfloor 16.06 \rfloor = \mathbf{16 \text{ calls}}$.

### Scenario C: High Answer Rate (70%), Very Long Talk Time (180s)
- **Inputs:** $A_a = 5$, $A_c = 30$, $C_r = 4$, $\hat{R}_{\text{ans}} = 0.70$, $\bar{T}_{\text{talk}} = 180$s.
- **Turnover:** $\text{Freed} = 30 \times (25 / 180) \times 0.75 = 3.12$ agents.
- **Total Capacity:** $5 + 3.12 = 8.12$ agents.
- **Pending Answers:** $4 \times 0.70 = 2.8$.
- **Net Capacity:** $8.12 - 2.8 = 5.32$ agents.
- **Raw Proposed:** $5.32 / 0.70 = 7.6$ calls.
- **Final Proposed:** $\lfloor 7.6 \times 0.85 \times 0.90 \times 0.90 \rfloor = \mathbf{5 \text{ calls}}$.
- *Reasoning:* With a 70% answer rate, predictive overdialing is severely throttled to near 1:1 to prevent mass simultaneous answers with insufficient agents.

### Scenario D: Dynamically Changing Answer Rate (Surge from 20% to 80%)
- When answer rate surges suddenly:
  1. The EWMA responds gradually, but the **Safety Controller** acts instantaneously on live in-flight answer counts.
  2. If an answer arrives without a free agent, the call is immediately cancelled under the zero-orphan rule.
  3. The pacing engine's $C_r \times \hat{R}_{\text{ans}}$ pending answer term rapidly expands, suppressing proposed calls to 0 until active ringing calls clear.

---

## 4. Structured Decision Audit Records

Every execution cycle emits a structured `PacingDecisionRecord`:
```json
{
  "cycle_id": "c-94821a",
  "campaign_id": 1,
  "timestamp": "2026-11-24T19:20:00Z",
  "inputs": {
    "available_agents": 10,
    "connected_agents": 20,
    "ringing_calls": 5,
    "ewma_answer_rate": 0.20,
    "ewma_talk_time_sec": 120.0,
    "provider_latency_ms": 120
  },
  "calculations": {
    "expected_freed_agents": 3.125,
    "net_capacity": 12.125,
    "raw_proposed": 60.625,
    "safety_multiplier": 0.688
  },
  "recommendation": {
    "proposed_calls": 41,
    "reasoning": "Paced 41 calls (Raw:60.6, NetCap:12.1, AnsRate:20.0%, Conf:0.90, LatFactor:1.00, Margin:0.85)"
  }
}
```
*CRITICAL:* The Predictive Pacing Engine produces this record as an **advisory proposal**. It has zero authority to dispatch calls directly.
