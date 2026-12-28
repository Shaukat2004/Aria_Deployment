# Project decisions

## Who uses Aria

Aura customers use Aria for spoken help with order questions, skincare policies, cancellations, and requests to reach a person. Support managers configure Aria, maintain the sample order dataset, review call records, and follow up on unresolved or handed-off calls. The order data in this project is synthetic; it is not connected to Aura's live order system.

## Three choices and what I rejected

1. **Use managed real-time voice services.** LiveKit carries the call, Sarvam handles speech recognition and speech generation, and OpenRouter provides the conversation model. This lets us focus on the support experience rather than building our own WebRTC, speech, and model infrastructure. We rejected owning that whole stack for this project; the trade-off is dependence on network quality, provider availability, and provider limits.

2. **Require proof and consent before risky actions.** Aria must verify an order with its ID and the customer's phone's last four digits, and must hear a fresh, explicit yes before canceling. A request for a person goes to a manager queue rather than pretending a transfer happened. We rejected letting the model infer identity or consent from conversational context because a mistaken cancellation is worse than asking one more question.

3. **Give managers durable, simple tools.** Call records and settings live in SQLite, and managers can review calls, see follow-ups, and edit or reset the synthetic dataset. We rejected browser-only history, which disappears too easily, and a full CRM or live order integration, which would add scope and risk before the core call flow is proven. SQLite is appropriate for this prototype, not a claim of production-scale storage.

## One AI mistake we caught

In the cancellation conversation, Aria could treat an earlier prompt or stale turn as the customer's confirmation, especially after a “no, then yes” exchange. That could authorize an action the customer had not just approved. We reproduced that sequence and added regression tests that require a new affirmative customer transcript before cancellation can proceed; a decline or ambiguous answer must leave the order unchanged.

## What is most likely to break at 50 simultaneous calls

The first visible problem is likely to be voice-provider or agent-worker capacity: slow speech responses, queued jobs, or provider rejections. Inside the app, SQLite write contention is another likely pressure point because transcript and tool events are written synchronously during calls. We have not load-tested 50 concurrent calls, so this is a risk assessment, not a measured capacity limit. Not yet tested due to limited tokens.
