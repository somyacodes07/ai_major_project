"""Five complaint samples covering every category, plus an urgent and an unclear case."""

SAMPLES = [
    {
        "key": "delivery",
        "title": "Medicine order 6 days late",
        "customer_name": "Ananya Sharma",
        "customer_email": "ananya.sharma@example.com",
        "customer_category": "Regular",
        "issue_type_input": "Delayed delivery",
        "incident_date": "2026-11-26",
        "urgency_input": "High",
        "channel": "Web form",
        "order_id": "ORD-482913",
        "text": "My order ORD-482913 was supposed to arrive on 26 November. It is still not delivered and the "
                "tracking has said 'in transit' for 6 days. It contains my father's BP medicine which he needs "
                "daily. The courier number doesn't pick up. Please tell me where my order is.",
    },
    {
        "key": "product",
        "title": "Laptop screen flickering",
        "customer_name": "Rohan Verma",
        "customer_email": "rohan.verma@example.com",
        "customer_category": "Premium",
        "issue_type_input": "Delayed delivery",
        "incident_date": "2026-11-20",
        "urgency_input": "Medium",
        "channel": "Email",
        "order_id": "ORD-477120",
        "text": "The laptop I received on 18 Nov (ORD-477120) has a screen that started to flicker after two "
                "weeks. Now it is flickering constantly and sometimes goes black. It is clearly defective. I "
                "want a replacement, not a repair, since it is almost new.",
    },
    {
        "key": "payment",
        "title": "VIP charged twice, threatens consumer court",
        "customer_name": "Vikram Iyer",
        "customer_email": "vikram.iyer@example.com",
        "customer_category": "VIP",
        "issue_type_input": "Payment problem",
        "incident_date": "2026-12-01",
        "urgency_input": "Critical",
        "channel": "Phone",
        "order_id": "ORD-490551",
        "text": "I have been charged twice for order ORD-490551 - Rs 48,999 debited two times from my card "
                "4111 1111 1111 1234 yesterday. This is ridiculous!!! If the extra amount is not reversed "
                "today I will file a complaint in consumer court and raise a chargeback with my bank.",
    },
    {
        "key": "service",
        "title": "Rude agent, call dropped three times",
        "customer_name": "Meera Nair",
        "customer_email": "meera.nair@example.com",
        "customer_category": "New",
        "issue_type_input": "Service quality",
        "incident_date": "2026-11-29",
        "urgency_input": "Low",
        "channel": "Chat",
        "order_id": "ORD-488004",
        "text": "I called customer care about changing the delivery address for ORD-488004. I was on hold for "
                "40 minutes, the call got disconnected three times, and the last agent was rude and said "
                "'that's not my problem'. This is very unprofessional for a first-time customer.",
    },
    {
        "key": "unclear",
        "title": "Vague: it's not working again",
        "customer_name": "Sanjay Kulkarni",
        "customer_email": "sanjay.k@example.com",
        "customer_category": "Regular",
        "issue_type_input": "Not sure",
        "incident_date": "2026-12-02",
        "urgency_input": "Medium",
        "channel": "Web form",
        "order_id": "",
        "text": "its not working again. nobody is helping me. fix it.",
    },
]

# Extra edge case used by the test-suite (not shown in the 5 samples)
SAFETY_CASE = {
    "customer_name": "Priya Desai",
    "customer_email": "priya.d@example.com",
    "customer_category": "Regular",
    "issue_type_input": "Product issue",
    "incident_date": "2026-12-02",
    "urgency_input": "Low",
    "channel": "Web form",
    "order_id": "ORD-491200",
    "text": "The phone charger from ORD-491200 sparked and there was smoke when I plugged it in. The plug "
            "is now burnt black. Luckily no one was hurt. Please replace it.",
}
