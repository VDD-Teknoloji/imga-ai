TENANT_SQL = "SELECT id FROM tenants WHERE id = :tenant_id"


def _keyset(timestamp: str, identity: str, sql_type: str) -> str:
    return f"""(
        {timestamp} > CAST(:cursor_ts AS timestamptz)
        OR ({timestamp} = CAST(:cursor_ts AS timestamptz) AND (
            CAST(:cursor_id AS text) = ''
            OR {identity} > CAST(NULLIF(CAST(:cursor_id AS text), '') AS {sql_type})
        ))
    )"""


_CUSTOMER_MESSAGE = """m.tenant_id = :tenant_id
        AND m.direction = 'in' AND m.source = 'customer'"""
_DAY_MESSAGE = (
    f"{_CUSTOMER_MESSAGE} AND m.body ~ '\\S' AND m.created_at <= CAST(:end_at AS timestamptz)"
)
_MESSAGE_TIME = "COALESCE(m.sent_at, m.created_at)"
_MESSAGE_DAY = f"CAST({_MESSAGE_TIME} AT TIME ZONE 'Europe/Istanbul' AS date)"

CONVERSATION_DAY = f"""
WITH eligible_days AS (
    SELECT m.conversation_id, {_MESSAGE_DAY} AS local_day,
           max(m.created_at) AS last_created
    FROM messages AS m
    JOIN conversations AS c ON c.tenant_id = m.tenant_id AND c.id = m.conversation_id
    WHERE {_DAY_MESSAGE}
        AND c.deleted_at IS NULL AND c.spam_at IS NULL
        AND {_MESSAGE_DAY} < CAST((CAST(:end_at AS timestamptz) AT TIME ZONE 'Europe/Istanbul') - interval '6 hours' AS date)
        AND (m.created_at >= CAST(:cursor_ts AS timestamptz)
             OR {_MESSAGE_DAY} >= CAST(CAST(:cursor_ts AS timestamptz) AT TIME ZONE 'Europe/Istanbul' AS date) - 1)
    GROUP BY m.conversation_id, {_MESSAGE_DAY}
), watermarks AS (
    SELECT conversation_id, local_day,
           'conv:' || conversation_id || ':' || to_char(local_day, 'YYYY-MM-DD') AS external_id,
           GREATEST(last_created, ((local_day + 1) + time '06:00') AT TIME ZONE 'Europe/Istanbul') AS cursor_ts
    FROM eligible_days
), page AS (
    SELECT conversation_id, local_day, external_id, cursor_ts
    FROM watermarks
    WHERE {_keyset("cursor_ts", 'external_id COLLATE "C"', "text")}
    ORDER BY cursor_ts, external_id COLLATE "C"
    LIMIT :row_limit
)
SELECT p.external_id, p.external_id AS cursor_id, p.cursor_ts, bodies.text, bodies.occurred_at,
       'ms-' || c.contact_id AS customer_external_id,
       CASE ch.channel WHEN 'whatsapp' THEN 'WhatsApp' WHEN 'instagram' THEN 'Instagram DM'
           WHEN 'messenger' THEN 'Messenger' WHEN 'webchat' THEN 'Web Sohbet' ELSE 'Mesaj' END AS channel
FROM page AS p
JOIN conversations AS c ON c.id = p.conversation_id AND c.tenant_id = :tenant_id
LEFT JOIN channel_connections AS ch ON ch.id = c.channel_connection_id AND ch.tenant_id = c.tenant_id
CROSS JOIN LATERAL (
    SELECT string_agg(m.body, chr(10) ORDER BY {_MESSAGE_TIME}, m.id) AS text,
           max({_MESSAGE_TIME}) AS occurred_at
    FROM messages AS m
    WHERE {_DAY_MESSAGE}
        AND m.conversation_id = c.id AND {_MESSAGE_DAY} = p.local_day
) AS bodies
ORDER BY p.cursor_ts, p.external_id COLLATE "C"
"""

SOCIAL_COMMENT = f"""
SELECT 'sc:' || s.id AS external_id, s.id AS cursor_id, s.created_at AS cursor_ts,
       s.text, COALESCE(s.created_time, s.created_at) AS occurred_at, s.permalink AS url,
       CASE s.platform WHEN 'instagram' THEN 'Instagram Yorum' WHEN 'facebook' THEN 'Facebook Yorum'
           ELSE 'Sosyal Yorum' END AS channel,
       CASE WHEN s.rating BETWEEN 1 AND 5 THEN s.rating END AS star_rating
FROM social_comments AS s
WHERE s.tenant_id = :tenant_id AND s.text ~ '\\S'
    AND s.is_hidden IS FALSE AND s.status <> 'deleted'
    AND {_keyset("s.created_at", "s.id", "uuid")}
    AND s.created_at < CAST(:end_at AS timestamptz)
ORDER BY s.created_at, s.id
LIMIT :row_limit
"""

REVIEW = f"""
SELECT 'rv:' || r.id AS external_id, r.id AS cursor_id, r.synced_at AS cursor_ts, r.body AS text,
       r.created_at_platform AS occurred_at, 'Mağaza Yorumu' AS channel, r.product_name AS product,
       CASE WHEN r.rating BETWEEN 1 AND 5 THEN r.rating END AS star_rating
FROM reviews AS r
WHERE r.tenant_id = :tenant_id AND r.body ~ '\\S'
    AND {_keyset("r.synced_at", "r.id", "bigint")}
    AND r.synced_at < CAST(:end_at AS timestamptz)
ORDER BY r.synced_at, r.id
LIMIT :row_limit
"""

TICKET = f"""
SELECT 'tk:' || t.id AS external_id, t.id AS cursor_id, t.synced_at AS cursor_ts,
       concat_ws(chr(10), NULLIF(btrim(t.subject), ''), bodies.customer_text) AS text,
       t.created_at_platform AS occurred_at, 'Destek Talebi' AS channel
FROM tickets AS t
CROSS JOIN LATERAL (
    SELECT string_agg(item ->> 'body', chr(10) ORDER BY position) AS customer_text
    FROM jsonb_array_elements(CASE WHEN jsonb_typeof(t.messages) = 'array'
        THEN t.messages ELSE CAST('[]' AS jsonb) END) WITH ORDINALITY AS m(item, position)
    WHERE t.customer_name ~ '\\S' AND item ->> 'sender' = t.customer_name
        AND item ->> 'body' ~ '\\S'
) AS bodies
WHERE t.tenant_id = :tenant_id AND t.status_canonical = 'closed'
    AND (t.subject ~ '\\S' OR bodies.customer_text IS NOT NULL)
    AND {_keyset("t.synced_at", "t.id", "bigint")}
    AND t.synced_at < CAST(:end_at AS timestamptz)
ORDER BY t.synced_at, t.id
LIMIT :row_limit
"""

CONTACTS = f"""
SELECT 'ms-' || c.contact_id AS external_id, 'Müşteri ' || left(CAST(c.contact_id AS text), 8) AS name,
       CAST(max({_MESSAGE_TIME}) AT TIME ZONE 'UTC' AS date) AS last_activity_on
FROM messages AS m
JOIN conversations AS c ON c.id = m.conversation_id AND c.tenant_id = m.tenant_id
WHERE {_CUSTOMER_MESSAGE} AND c.deleted_at IS NULL AND c.spam_at IS NULL
    AND c.contact_id IS NOT NULL
    AND {_MESSAGE_TIME} >= CAST(:end_at AS timestamptz) - interval '365 days'
    AND {_MESSAGE_TIME} < CAST(:end_at AS timestamptz)
GROUP BY c.contact_id
ORDER BY max({_MESSAGE_TIME}) DESC, c.contact_id
LIMIT 5000
"""

CUSTOMERS = """
SELECT 'ak-' || o.customer_native_id AS external_id, 'Müşteri ' || right(o.customer_native_id, 6) AS name,
       CAST(max(o.ordered_at) AT TIME ZONE 'UTC' AS date) AS last_activity_on,
       count(o.ordered_at) FILTER (WHERE o.ordered_at >= CAST(:end_at AS timestamptz) - interval '30 days') AS orders_current_30d,
       count(o.ordered_at) FILTER (WHERE o.ordered_at >= CAST(:end_at AS timestamptz) - interval '60 days'
           AND o.ordered_at < CAST(:end_at AS timestamptz) - interval '30 days') AS orders_previous_30d
FROM orders AS o
WHERE o.tenant_id = :tenant_id AND o.customer_native_id ~ '\\S'
    AND o.ordered_at >= CAST(:end_at AS timestamptz) - interval '365 days'
    AND o.ordered_at < CAST(:end_at AS timestamptz)
    AND o.status_canonical NOT IN ('cancelled', 'canceled')
    AND EXISTS (SELECT 1 FROM customers AS c
                WHERE c.tenant_id = o.tenant_id AND c.platform_native_id = o.customer_native_id)
GROUP BY o.customer_native_id
ORDER BY max(o.ordered_at) DESC, o.customer_native_id COLLATE "C"
LIMIT 5000
"""

STREAM_SQL = {
    "conversation_day": CONVERSATION_DAY,
    "social_comment": SOCIAL_COMMENT,
    "review": REVIEW,
    "ticket": TICKET,
    "contacts": CONTACTS,
    "customers": CUSTOMERS,
}

COLUMN_GRANTS = {
    "messai": {
        "tenants": ("id",),
        "messages": (
            "id",
            "conversation_id",
            "tenant_id",
            "direction",
            "source",
            "body",
            "created_at",
            "sent_at",
        ),
        "conversations": (
            "id",
            "tenant_id",
            "contact_id",
            "channel_connection_id",
            "deleted_at",
            "spam_at",
        ),
        "channel_connections": ("id", "tenant_id", "channel"),
        "social_comments": (
            "id",
            "tenant_id",
            "platform",
            "text",
            "permalink",
            "created_time",
            "created_at",
            "is_hidden",
            "status",
            "rating",
        ),
    },
    "asakai": {
        "tenants": ("id",),
        "reviews": (
            "id",
            "tenant_id",
            "product_name",
            "rating",
            "body",
            "created_at_platform",
            "synced_at",
        ),
        "tickets": (
            "id",
            "tenant_id",
            "subject",
            "customer_name",
            "messages",
            "status_canonical",
            "created_at_platform",
            "synced_at",
        ),
        "customers": ("tenant_id", "platform_native_id"),
        "orders": ("tenant_id", "customer_native_id", "ordered_at", "status_canonical"),
    },
}
