# How stories are ranked (edit freely — the AI reads this every run)

Every item is scored 1–5 on three criteria. The pipeline combines them into one
score from 0 to 100 (weights are set in pipeline/common.py, RANK_WEIGHTS).

## Urgency — does it need attention now?
5 = happening now or a decision/deadline within days (vote, ruling, sanctions,
    escalation, market shock, rate decision)
4 = decided or announced this week with near-term effects
3 = developing story, matters within weeks or months
2 = slow-moving trend or scheduled long-term process
1 = background, evergreen or retrospective

## Europe relevance — how much does it matter geopolitically for Europe?
5 = direct, major impact on Europe's security, economy, energy, or on EU law/policy
4 = clear impact on the EU, a major member state, or Europe's key partners/rivals
    (US, China, Russia, UK, Türkiye, Gulf, India, Africa)
3 = indirect impact via trade, markets, migration, supply chains or alliances
2 = mostly regional elsewhere, small spill-over to Europe
1 = no meaningful link to Europe

## Professional value — for someone in international business, strategy and public policy
5 = changes the playing field: new rules, market access, major risks or opportunities
    that organisations must respond to — or a major shift in how leading consultancies,
    advisers and investors see the world or run their business (flagship outlooks, big
    mergers, scandals, regulation of advisers)
4 = strong input for strategy or policy work (key data, major report, policy shift)
3 = useful context or analysis worth knowing
2 = niche or mostly of academic interest
1 = trivia, PR or no practical use
