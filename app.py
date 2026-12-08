from datetime import date, timedelta
from flask import Flask, jsonify, render_template, request
import psycopg2
import psycopg2.extras

try:
    from dateutil.relativedelta import relativedelta
    HAS_DATEUTIL = True
except ImportError:
    HAS_DATEUTIL = False

app = Flask(__name__)

# Adatbázis kapcsolat konfigurációja
DB_CONFIG = {
    "dbname": "bamosz",
    "user": "postgres",
    "password": "Netex111-",
    "host": "localhost",
    "port": "5432",
}

DURATION_OPTIONS = [
    ("1w", "1 hét"),
    ("1m", "1 hónap"),
    ("3m", "3 hónap"),
    ("6m", "6 hónap"),
    ("1y", "1 év"),
    ("3y", "3 év"),
    ("5y", "5 év"),
    ("10y", "10 év"),
]


def get_db_connection():
    return psycopg2.connect(**DB_CONFIG)


def to_date_key(date_str: str) -> int:
    """'YYYY-MM-DD' formátumú dátumsztringet YYYYMMDD datum_kulcs egész számmá alakít."""
    return int(date.fromisoformat(date_str).strftime("%Y%m%d"))


def get_db_date_bounds(cur):
    """Visszaadja a (min_datum, max_datum) párt 'YYYY-MM-DD' sztringként (vagy None-t, ha üres)."""
    cur.execute("""
        SELECT
            MIN(d.datum) AS min_datum,
            MAX(d.datum) AS max_datum
        FROM dm_star.fact_arfolyam_napi fa
        JOIN dm_star.dim_datum d ON fa.datum_kulcs = d.datum_kulcs
        WHERE fa.arfolyam IS NOT NULL;
    """)
    row = cur.fetchone()
    if not row:
        return None, None
    min_d = row["min_datum"].strftime("%Y-%m-%d") if row["min_datum"] else None
    max_d = row["max_datum"].strftime("%Y-%m-%d") if row["max_datum"] else None
    return min_d, max_d


def compute_start_date(end_date_str: str, duration: str, fallback_start: str) -> str:
    if not duration:
        return fallback_start
    try:
        d_end = date.fromisoformat(end_date_str)
    except ValueError:
        d_end = date.today()

    if HAS_DATEUTIL:
        delta_map = {
            "1w": relativedelta(weeks=1),
            "1m": relativedelta(months=1),
            "3m": relativedelta(months=3),
            "6m": relativedelta(months=6),
            "1y": relativedelta(years=1),
            "3y": relativedelta(years=3),
            "5y": relativedelta(years=5),
            "10y": relativedelta(years=10),
        }
    else:
        delta_map = {
            "1w": timedelta(days=7),
            "1m": timedelta(days=30),
            "3m": timedelta(days=91),
            "6m": timedelta(days=182),
            "1y": timedelta(days=365),
            "3y": timedelta(days=365 * 3),
            "5y": timedelta(days=365 * 5),
            "10y": timedelta(days=365 * 10),
        }

    delta = delta_map.get(duration)
    if not delta:
        return fallback_start
    return (d_end - delta).strftime("%Y-%m-%d")


def get_filter_options(cur):
    cur.execute(
        "SELECT DISTINCT alap_neve FROM dm_star.dim_alap "
        "WHERE statusz = 'Aktív' AND alap_neve IS NOT NULL ORDER BY alap_neve;"
    )
    alap_nevek = [row["alap_neve"] for row in cur.fetchall()]

    cur.execute(
        "SELECT DISTINCT alapkezelo FROM dm_star.dim_alap "
        "WHERE alapkezelo IS NOT NULL ORDER BY alapkezelo;"
    )
    alapkezelok = [row["alapkezelo"] for row in cur.fetchall()]

    cur.execute(
        "SELECT DISTINCT bef_pol_szerinti_kategoria FROM dm_star.dim_alap "
        "WHERE bef_pol_szerinti_kategoria IS NOT NULL ORDER BY bef_pol_szerinti_kategoria;"
    )
    politikak = [row["bef_pol_szerinti_kategoria"] for row in cur.fetchall()]

    return alap_nevek, alapkezelok, politikak


def query_fund_returns(
    cur,
    start_date,
    end_date,
    selected_alap="",
    selected_kezelo="",
    selected_politika="",
    limit=None,
):
    start_key = to_date_key(start_date)
    end_key = to_date_key(end_date)

    query = """
        WITH start_arf AS (
            SELECT DISTINCT ON (fa.alap_kulcs)
                fa.alap_kulcs,
                d.datum AS d_start,
                fa.arfolyam AS arf_start
            FROM dm_star.fact_arfolyam_napi fa
            JOIN dm_star.dim_datum d ON fa.datum_kulcs = d.datum_kulcs
            WHERE fa.datum_kulcs <= %s
              AND fa.arfolyam IS NOT NULL
            ORDER BY fa.alap_kulcs, fa.datum_kulcs DESC
        ),
        end_arf AS (
            SELECT DISTINCT ON (fa.alap_kulcs)
                fa.alap_kulcs,
                d.datum AS d_end,
                fa.arfolyam AS arf_end
            FROM dm_star.fact_arfolyam_napi fa
            JOIN dm_star.dim_datum d ON fa.datum_kulcs = d.datum_kulcs
            WHERE fa.datum_kulcs <= %s
              AND fa.arfolyam IS NOT NULL
            ORDER BY fa.alap_kulcs, fa.datum_kulcs DESC
        )
        SELECT
            f.alap_kulcs,
            f.isin,
            f.alap_neve,
            f.alapkezelo,
            f.bef_pol_szerinti_kategoria AS befektetesi_politika,
            s.arf_start,
            e.arf_end,
            s.d_start,
            e.d_end,
            CASE
                WHEN s.arf_start > 0 AND e.d_end > s.d_start THEN
                    (e.arf_end / s.arf_start) - 1
                ELSE 0
            END AS idoszak_hozam,
            CASE
                WHEN s.arf_start > 0 AND (e.d_end - s.d_start) > 0 THEN
                    POWER(e.arf_end / s.arf_start, 365.0 / (e.d_end - s.d_start)) - 1
                ELSE 0
            END AS evesitett_hozam
        FROM dm_star.dim_alap f
        JOIN start_arf s ON f.alap_kulcs = s.alap_kulcs
        JOIN end_arf e ON f.alap_kulcs = e.alap_kulcs
        WHERE 1=1
    """
    params = [start_key, end_key]

    if selected_alap:
        query += " AND f.alap_neve = %s"
        params.append(selected_alap)
    if selected_kezelo:
        query += " AND f.alapkezelo = %s"
        params.append(selected_kezelo)
    if selected_politika:
        query += " AND f.bef_pol_szerinti_kategoria = %s"
        params.append(selected_politika)

    query += " ORDER BY evesitett_hozam DESC"
    if limit is not None:
        query += " LIMIT %s"
        params.append(limit)
    query += ";"

    cur.execute(query, params)
    return cur.fetchall()


def compute_chart_averages(rows):
    kezelo_sums = {}
    kezelo_counts = {}
    politika_sums = {}
    politika_counts = {}

    for r in rows:
        eves = float(r["evesitett_hozam"] or 0.0) * 100.0

        kezelo = r["alapkezelo"]
        if kezelo:
            kezelo_sums[kezelo] = kezelo_sums.get(kezelo, 0.0) + eves
            kezelo_counts[kezelo] = kezelo_counts.get(kezelo, 0) + 1

        politika = r["befektetesi_politika"]
        if politika:
            politika_sums[politika] = politika_sums.get(politika, 0.0) + eves
            politika_counts[politika] = politika_counts.get(politika, 0) + 1

    kezelo_avg = sorted(
        [(k, round(kezelo_sums[k] / kezelo_counts[k], 2)) for k in kezelo_sums],
        key=lambda x: x[1],
        reverse=True,
    )
    politika_avg = sorted(
        [(p, round(politika_sums[p] / politika_counts[p], 2)) for p in politika_sums],
        key=lambda x: x[1],
        reverse=True,
    )
    return kezelo_avg, politika_avg


@app.route("/", methods=["GET", "POST"])
def index():
    conn = get_db_connection()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    today_str = date.today().strftime("%Y-%m-%d")
    db_min_date, db_max_date = get_db_date_bounds(cur)
    default_start = db_min_date or today_str
    default_end = db_max_date or today_str

    if request.method == "POST":
        selected_duration = request.form.get("duration", "")
        end_date = request.form.get("end_date") or default_end
        start_date = request.form.get("start_date") or default_start

        if request.form.get("duration_changed") == "1" and selected_duration:
            start_date = compute_start_date(end_date, selected_duration, start_date)

        selected_alap = request.form.get("alap_neve", "")
        selected_kezelo = request.form.get("alapkezelo", "")
        selected_politika = request.form.get("bef_pol_szerinti_kategoria", "")
        limit = int(request.form.get("limit", 10))
    else:
        selected_duration = request.args.get("duration", "")
        end_date = request.args.get("end_date") or default_end
        start_date = request.args.get("start_date") or (
            compute_start_date(end_date, selected_duration, default_start)
            if selected_duration
            else default_start
        )
        selected_alap = request.args.get("alap_neve", "")
        selected_kezelo = request.args.get("alapkezelo", "")
        selected_politika = request.args.get("bef_pol_szerinti_kategoria", "")
        limit = int(request.args.get("limit", 10))

    alap_nevek, alapkezelok, politikak = get_filter_options(cur)

    results = query_fund_returns(
        cur,
        start_date=start_date,
        end_date=end_date,
        selected_alap=selected_alap,
        selected_kezelo=selected_kezelo,
        selected_politika=selected_politika,
        limit=limit,
    )

    all_rows_for_charts = query_fund_returns(
        cur,
        start_date=start_date,
        end_date=end_date,
    )
    kezelo_avg, politika_avg = compute_chart_averages(all_rows_for_charts)

    cur.close()
    conn.close()

    return render_template(
        "index.html",
        duration_options=DURATION_OPTIONS,
        selected_duration=selected_duration,
        alap_nevek=alap_nevek,
        alapkezelok=alapkezelok,
        politikak=politikak,
        start_date=start_date,
        end_date=end_date,
        selected_alap=selected_alap,
        selected_kezelo=selected_kezelo,
        selected_politika=selected_politika,
        limit=limit,
        results=results,
        kezelo_labels=[x[0] for x in kezelo_avg],
        kezelo_values=[x[1] for x in kezelo_avg],
        politika_labels=[x[0] for x in politika_avg],
        politika_values=[x[1] for x in politika_avg],
    )


@app.route("/elemzes", methods=["GET"])
def elemzes():
    conn = get_db_connection()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    today_str = date.today().strftime("%Y-%m-%d")
    db_min_date, db_max_date = get_db_date_bounds(cur)
    default_start = db_min_date or today_str
    default_end = db_max_date or today_str

    selected_duration = request.args.get("duration", "")
    end_date = request.args.get("end_date") or default_end
    start_date = request.args.get("start_date") or (
        compute_start_date(end_date, selected_duration, default_start)
        if selected_duration
        else default_start
    )

    rows = query_fund_returns(cur, start_date=start_date, end_date=end_date)

    cur.close()
    conn.close()

    kezelo_avg, politika_avg = compute_chart_averages(rows)

    return render_template(
        "elemzes.html",
        duration_options=DURATION_OPTIONS,
        selected_duration=selected_duration,
        start_date=start_date,
        end_date=end_date,
        kezelo_labels=[x[0] for x in kezelo_avg],
        kezelo_values=[x[1] for x in kezelo_avg],
        politika_labels=[x[0] for x in politika_avg],
        politika_values=[x[1] for x in politika_avg],
    )


@app.route("/api/filter-options", methods=["GET"])
def filter_options():
    kezelo = request.args.get("alapkezelo", "")
    politika = request.args.get("bef_pol_szerinti_kategoria", "")

    conn = get_db_connection()
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    alap_query = (
        "SELECT DISTINCT alap_neve FROM dm_star.dim_alap "
        "WHERE statusz = 'Aktív' AND alap_neve IS NOT NULL"
    )
    alap_params = []
    if kezelo:
        alap_query += " AND alapkezelo = %s"
        alap_params.append(kezelo)
    if politika:
        alap_query += " AND bef_pol_szerinti_kategoria = %s"
        alap_params.append(politika)
    alap_query += " ORDER BY alap_neve;"

    cur.execute(alap_query, alap_params)
    alap_rows = cur.fetchall()

    meta_query = (
        "SELECT DISTINCT alapkezelo, bef_pol_szerinti_kategoria "
        "FROM dm_star.dim_alap WHERE 1=1"
    )
    meta_params = []
    if kezelo:
        meta_query += " AND alapkezelo = %s"
        meta_params.append(kezelo)
    if politika:
        meta_query += " AND bef_pol_szerinti_kategoria = %s"
        meta_params.append(politika)

    cur.execute(meta_query, meta_params)
    meta_rows = cur.fetchall()

    cur.close()
    conn.close()

    return jsonify({
        "alap_nevek": [r["alap_neve"] for r in alap_rows],
        "alapkezelok": sorted(
            list(set(r["alapkezelo"] for r in meta_rows if r["alapkezelo"]))
        ),
        "politikak": sorted(
            list(
                set(
                    r["bef_pol_szerinti_kategoria"]
                    for r in meta_rows
                    if r["bef_pol_szerinti_kategoria"]
                )
            )
        ),
    })


if __name__ == "__main__":
    app.run(debug=True, port=5000)