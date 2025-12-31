# ==============================================================================
# 1. Imports
# ==============================================================================
from flask import Flask, render_template, request, redirect, url_for, flash
import sqlite3
import pandas as pd
import calendar
from datetime import date, datetime
from dateutil.relativedelta import relativedelta
from contextlib import contextmanager  # ✅ DB接続管理のために追加

# ==============================================================================
# 2. Configuration & App Setup
# ==============================================================================
DB_FILE = "kakeibo.db"
MEMBERS = ["りん", "まほ"]
ALL_MEMBER_KEY = "all"

app = Flask(__name__)
app.secret_key = "change_this_to_a_random_value"
app.debug = True


# ==============================================================================
# 3. Database Management (✅ リファクタリングの核)
# ==============================================================================
@contextmanager
def get_db_connection(commit=False):
    """
    DB接続とクローズ、コミット/ロールバックを管理するコンテキストマネージャ
    使用方法:
    - 読み取り: with get_db_connection() as conn:
    - 書き込み: with get_db_connection(commit=True) as conn:
    """
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row  # 常に辞書形式で結果を取得
    try:
        yield conn
    except sqlite3.Error as e:
        if commit:
            conn.rollback()  # エラー時はロールバック
        print(f"Database error: {e}")
        raise  # エラーを再送出
    else:
        if commit:
            conn.commit()  # 正常終了時のみコミット
    finally:
        conn.close()  # 常にクローズ


# ==============================================================================
# 4. Database Layer Functions (DB操作関数)
# ==============================================================================
def init_db():
    """ DB初期化 (テーブル作成) """
    with get_db_connection(commit=True) as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS kakeibo (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT, kubun TEXT, item TEXT,
                money INTEGER, memo TEXT, paid_by TEXT, paid_for TEXT
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS koteishutsu (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                day_of_month INTEGER, kubun TEXT, item TEXT,
                money INTEGER, memo TEXT, paid_by TEXT, paid_for TEXT,
                start_date TEXT DEFAULT (strftime('%Y-%m-%d', 'now', 'start of month')),
                end_date TEXT DEFAULT '9999-12-31'
            )
        ''')

# --- kakeibo (通常明細) テーブル ---


def add_data(d, kubun, item, money, memo, paid_by, paid_for):
    sql = "INSERT INTO kakeibo (date, kubun, item, money, memo, paid_by, paid_for) VALUES (?, ?, ?, ?, ?, ?, ?)"
    with get_db_connection(commit=True) as conn:
        conn.execute(sql, (d, kubun, item, money, memo, paid_by, paid_for))


def update_data(id, d, kubun, item, money, memo, paid_by, paid_for):
    sql = "UPDATE kakeibo SET date=?, kubun=?, item=?, money=?, memo=?, paid_by=?, paid_for=? WHERE id=?"
    with get_db_connection(commit=True) as conn:
        conn.execute(sql, (d, kubun, item, money, memo, paid_by, paid_for, id))


def delete_data(id):
    with get_db_connection(commit=True) as conn:
        conn.execute("DELETE FROM kakeibo WHERE id = ?", (id,))


def get_data_by_id(entry_id):
    with get_db_connection() as conn:
        data = conn.execute(
            "SELECT * FROM kakeibo WHERE id = ?", (entry_id,)).fetchone()
    return data


def load_all_regular_data():
    """ 全期間のkakeiboデータをDataFrameで取得 (明細一覧・検索用) """
    with get_db_connection() as conn:
        df = pd.read_sql("SELECT * FROM kakeibo", conn, parse_dates=["date"])
    return df


def load_regular_data_for_month(year, month):
    """
    ✅ 効率化: 指定月のkakeiboデータのみをDBから取得
    (strftimeは 'YYYY-MM-DD' 形式のテキストでも動作する)
    """
    query = "SELECT * FROM kakeibo WHERE strftime('%Y', date) = ? AND strftime('%m', date) = ?"
    params = (str(year), f"{month:02d}")
    with get_db_connection() as conn:
        df = pd.read_sql(query, conn, params=params, parse_dates=["date"])
    return df

# --- koteishutsu (固定支出) テーブル ---


def add_fixed_data(day_of_month, item, money, memo, paid_by, paid_for, start_date, end_date):
    sql = "INSERT INTO koteishutsu (day_of_month, kubun, item, money, memo, paid_by, paid_for, start_date, end_date) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
    with get_db_connection(commit=True) as conn:
        conn.execute(sql, (day_of_month, '支出', item,
                     money, memo, paid_by, paid_for, start_date, end_date))


def update_fixed_data(id, day_of_month, item, money, memo, paid_by, paid_for, start_date, end_date):
    sql = "UPDATE koteishutsu SET day_of_month=?, item=?, money=?, memo=?, paid_by=?, paid_for=?, start_date=?, end_date=? WHERE id=?"
    with get_db_connection(commit=True) as conn:
        conn.execute(sql, (day_of_month, item, money,
                     memo, paid_by, paid_for, start_date, end_date, id))


def delete_fixed_data(id):
    with get_db_connection(commit=True) as conn:
        conn.execute("DELETE FROM koteishutsu WHERE id = ?", (id,))


def get_fixed_data_by_id(entry_id):
    with get_db_connection() as conn:
        data = conn.execute(
            "SELECT * FROM koteishutsu WHERE id = ?", (entry_id,)).fetchone()
    return data


def load_all_fixed_data_df():
    """ 固定支出データをDataFrameで取得 """
    with get_db_connection() as conn:
        df = pd.read_sql("SELECT * FROM koteishutsu", conn)
    return df


def load_all_fixed_data_list():
    """ 固定支出データを日付順の辞書リストで取得 (fixed_expensesページ用) """
    with get_db_connection() as conn:
        data = conn.execute(
            "SELECT * FROM koteishutsu ORDER BY day_of_month").fetchall()
    return [dict(row) for row in data]  # row_factoryのおかげでdict()変換が容易


# ==============================================================================
# 5. Business Logic / Service Functions (ビジネスロジック関数)
# ==============================================================================

def _create_fixed_entries_for_month(df_fixed, year, month):
    """
    ✅ ロジック共通化: 固定支出DataFrameを当月の明細リストに変換
    (index, settlementから呼び出される)
    """
    fixed_entries = []

    if not df_fixed.empty:
        last_day = calendar.monthrange(year, month)[1]
        for _, row in df_fixed.iterrows():
            # ✅ 期間チェックロジックを追加
            fixed_start = datetime.strptime(row['start_date'], "%Y-%m-%d")
            fixed_end = datetime.strptime(row['end_date'], "%Y-%m-%d")
            day_of_month = row['day_of_month']

            # 支払い日が月の最終日を超えないように調整
            d = datetime(year, month, min(day_of_month, last_day))

            if fixed_start <= d <= fixed_end:
                fixed_entries.append({
                    'id': f"fixed_{row['id']}",
                    'date': d,  # datetimeオブジェクト
                    'kubun': row['kubun'],
                    'item': row['item'] + " (固定支出)",
                    'money': row['money'],
                    'memo': row['memo'],
                    'paid_by': row['paid_by'],
                    'paid_for': row['paid_for'],
                    'is_fixed': True
                })
    return fixed_entries


def _parse_entry_form(form):
    """
    ✅ ロジック共通化: 通常明細フォームの解析と検証
    """
    data = {}
    data["date"] = form.get("date")
    data["kubun"] = form.get("kubun")
    data["item"] = form.get("item", "")
    data["money_str"] = form.get("money", "0")
    data["memo"] = form.get("memo", "")

    if data["kubun"] == "支出":
        data["paid_by"] = form.get("paid_by", MEMBERS[0])
        data["paid_for"] = form.get("paid_for", "両方")
    else:  # 収入
        data["paid_by"] = form.get("received_by", MEMBERS[0])
        data["paid_for"] = form.get("received_by", MEMBERS[0])

    # 型変換と検証
    try:
        data["dt"] = datetime.strptime(
            data["date"], "%Y-%m-%d").date()  # リダイレクト用
        data["money"] = int(data["money_str"])  # DB保存用
    except Exception:
        raise ValueError("日付は YYYY-MM-DD、金額は整数で入力してください。")

    return data


def _parse_fixed_expense_form(form):
    """
    ✅ ロジック共通化: 固定支出フォームの解析と検証
    """
    data = {}
    data["day_of_month_str"] = form.get("day_of_month", "1")
    data["item"] = form.get("item", "")
    data["money_str"] = form.get("money", "0")
    data["memo"] = form.get("memo", "")
    data["paid_by"] = form.get("paid_by", MEMBERS[0])
    data["paid_for"] = form.get("paid_for", "両方")
    data["start_date"] = form.get("start_date", "2025-10-01")
    data["end_date"] = form.get("end_date", "9999-12-31")

    # 終了日付が空の場合
    if not data["end_date"]:
        data["end_date"] = "9999-12-31"

    try:
        data["day_of_month"] = int(data["day_of_month_str"])  # DB保存用
        data["money"] = int(data["money_str"])  # DB保存用
        if not (1 <= data["day_of_month"] <= 28):
            raise ValueError("支払い日は1日から28日の間で指定してください。")
    except Exception as e:
        raise ValueError(str(e))  # 独自のValueErrorを再送出

    return data


def get_index_page_data(year, month, member):
    """
    ✅ ロジック分離: indexページに必要なデータをまとめて取得・処理
    """
    # 1. データベースからデータを取得 (✅ 効率化: 当月分のみ)
    df_regular = load_regular_data_for_month(year, month)
    df_fixed = load_all_fixed_data_df()

    # 2. 当月分の固定支出明細を作成
    fixed_entries_for_month = _create_fixed_entries_for_month(
        df_fixed, year, month)

    # 3. 通常明細を整形
    if not df_regular.empty:
        df_regular["is_fixed"] = False
        regular_entries_for_month = df_regular.to_dict('records')
    else:
        regular_entries_for_month = []

    # 4. 通常明細と固定支出明細を結合
    all_entries_for_month = regular_entries_for_month + fixed_entries_for_month

    if not all_entries_for_month:
        return {
            "daily_summary": {},
            "month_summary": {"income": 0, "expense": 0, "balance": 0},
            "all_entries_for_month": []
        }

    # 5. DataFrameに変換して集計
    df_all_month = pd.DataFrame(all_entries_for_month)
    df_all_month['date_only'] = df_all_month['date'].apply(lambda x: x.date())

    df_summary = df_all_month.copy()

    # 6. メンバーで絞り込み (集計用)
    if member != ALL_MEMBER_KEY:
        # 割り勘は半額に
        df_summary.loc[df_summary["paid_for"] == "両方", "money"] /= 2
        # 負担者が相手のものは除去
        df_summary = df_summary.loc[
            (df_summary["paid_for"] == member) | (
                df_summary["paid_for"] == "両方")
        ]

    # 7. 日別集計
    daily_summary_df = (
        df_summary.groupby(["date_only", "kubun"])["money"]
        .sum()
        .unstack(fill_value=0)
    )
    daily_summary = {
        d.strftime("%Y-%m-%d"): row.dropna().to_dict()
        for d, row in daily_summary_df.iterrows()
    }

    # 8. 月次合計
    income_sum = df_summary[df_summary["kubun"] == "収入"]["money"].sum()
    expense_sum = df_summary[df_summary["kubun"] == "支出"]["money"].sum()
    balance = income_sum - expense_sum
    month_summary = {
        "income": income_sum,
        "expense": expense_sum,
        "balance": balance
    }

    return {
        "daily_summary": daily_summary,
        "month_summary": month_summary,
        "all_entries_for_month": df_all_month.to_dict("records")
    }


def calculate_settlement(year, month):
    """
    ✅ ロジック分離: 指定された年月の清算処理
    """
    # 1. データベースからデータを取得
    df_regular = load_regular_data_for_month(year, month)
    df_fixed = load_all_fixed_data_df()

    # 2. 当月分の固定支出明細を作成 (日付はdatetimeオブジェクト)
    fixed_entries_for_month = _create_fixed_entries_for_month(
        df_fixed, year, month)

    # 3. 通常明細を整形
    if not df_regular.empty:
        regular_entries_for_month = df_regular.to_dict('records')
    else:
        regular_entries_for_month = []

    # 4. 結合
    all_entries_for_month = regular_entries_for_month + fixed_entries_for_month

    if not all_entries_for_month:
        # データが何もない場合
        return {
            "settlement_message": f"{year}年 {month}月の清算対象の取引がないため、清算は不要です。",
            "balance": 0, "total_shared_expense": 0, "rin_paid": 0, "maho_paid": 0,
            "payer": "", "receiver": "", "payment_amount": 0, "shared_entries": []
        }

    df_all_month = pd.DataFrame(all_entries_for_month)

    # 5. 清算ロジック
    df_expense = df_all_month[df_all_month["kubun"] == "支出"].copy()

    # 割り勘または建て替え対象の支出を抽出
    df_shared = df_expense[df_expense["paid_for"]
                           != df_expense["paid_by"]].copy()

    if df_shared.empty:
        # 清算対象がない場合
        return {
            "settlement_message": f"{year}年 {month}月の割り勘・建て替え対象の支出はありません。",
            "balance": 0, "total_shared_expense": 0, "rin_paid": 0, "maho_paid": 0,
            "payer": "", "receiver": "", "payment_amount": 0, "shared_entries": []
        }

    # 割り勘は半額に
    df_shared.loc[df_shared["paid_for"] == "両方", "money"] /= 2

    # 各メンバーが支払った「清算対象」の合計
    paid_by_summary = df_shared.groupby("paid_by")["money"].sum()
    rin_paid = paid_by_summary.get(MEMBERS[0], 0)
    maho_paid = paid_by_summary.get(MEMBERS[1], 0)
    total_shared_expense = rin_paid + maho_paid

    # りんの立て替え額 (プラスならまほが払う、マイナスならりんが払う)
    rin_balance = round(rin_paid - maho_paid)

    # 6. 結果の作成
    if rin_balance > 0:
        payer, receiver, payment_amount = MEMBERS[1], MEMBERS[0], rin_balance
    elif rin_balance < 0:
        payer, receiver, payment_amount = MEMBERS[0], MEMBERS[1], abs(
            rin_balance)
    else:
        payer, receiver, payment_amount = "", "", 0

    if payment_amount > 0:
        settlement_message = f"{payer}が**{receiver}**に **{payment_amount: ,}** 円 支払う必要があります。"
    else:
        settlement_message = f"{year}年 {month}月の割り勘対象の支出について、清算は不要です。"

    # 表示用の明細リスト
    # 'date' は datetime オブジェクトなので、文字列に変換
    df_shared['date_str'] = df_shared['date'].apply(
        lambda d: d.strftime('%Y-%m-%d') if isinstance(d, datetime) else str(d))
    shared_entries = df_shared[['date_str', 'item', 'money', 'paid_by', 'memo']]\
        .sort_values('date_str', ascending=False).to_dict("records")

    return {
        "settlement_message": settlement_message,
        "balance": rin_balance,
        "total_shared_expense": total_shared_expense,
        "rin_paid": rin_paid,
        "maho_paid": maho_paid,
        "payer": payer,
        "receiver": receiver,
        "payment_amount": payment_amount,
        "shared_entries": shared_entries
    }


def get_all_entries_for_details(query=None):
    """
    ✅ ロジック分離: 明細一覧ページ（全期間・検索）のデータを取得
    """
    df_regular = load_all_regular_data()  # 全期間
    df_fixed = load_all_fixed_data_df()  # 全期間

    all_entries = []

    # 1. 通常の明細
    if not df_regular.empty:
        if pd.api.types.is_datetime64_any_dtype(df_regular["date"]):
            df_regular["date"] = df_regular["date"].dt.strftime('%Y-%m-%d')

        df_regular["kubun_display"] = df_regular["kubun"]
        df_regular["is_fixed"] = False
        df_regular["original_id"] = df_regular["id"]

        if query:
            search_mask = df_regular['item'].str.contains(query, case=False, na=False) | \
                df_regular['memo'].str.contains(query, case=False, na=False)
            df_regular = df_regular[search_mask]

        all_entries.extend(df_regular.to_dict('records'))

    # 2. 固定支出 (ダミーレコード)
    if not df_fixed.empty:
        df_fixed["sort_key"] = df_fixed["day_of_month"].apply(
            lambda d: f"0000-00-{d:02d}")
        df_fixed["kubun_display"] = "支出 (固定)"
        df_fixed["is_fixed"] = True
        df_fixed.rename(columns={'id': 'original_id'}, inplace=True)
        df_fixed["id"] = df_fixed["original_id"].apply(lambda x: f"fixed_{x}")

        if query:
            search_mask = df_fixed['item'].str.contains(query, case=False, na=False) | \
                df_fixed['memo'].str.contains(query, case=False, na=False)
            df_fixed = df_fixed[search_mask]

        all_entries.extend(df_fixed.to_dict('records'))

    if not all_entries:
        return []

    # 3. 結合とソート
    df_all = pd.DataFrame(all_entries)
    df_all.loc[df_all['is_fixed'] == False, 'sort_key'] = df_all['date']
    df_all = df_all.sort_values('sort_key', ascending=False)

    if 'sort_key' in df_all.columns:
        df_all = df_all.drop(columns=['sort_key'])

    return df_all.to_dict('records')


def get_expense_breakdown_data(year, month, member):
    """
    指定された月とメンバーの支出をカテゴリ別に集計し、Chart.js用のデータを作成する。
    """
    # 1. データベースからデータを取得
    df_regular = load_regular_data_for_month(year, month)
    df_fixed = load_all_fixed_data_df()

    # 2. 当月分の固定支出明細を作成
    fixed_entries_for_month = _create_fixed_entries_for_month(
        df_fixed, year, month)

    # 3. 通常明細と固定支出明細を結合
    all_entries_for_month = (
        df_regular.to_dict('records') if not df_regular.empty else []
    ) + fixed_entries_for_month

    if not all_entries_for_month:
        return {"labels": [], "data": [], "total_expense": 0}

    # 4. DataFrameに変換
    df_all_month = pd.DataFrame(all_entries_for_month)

    # 5. 支出のみに絞り込み
    df_expense = df_all_month.loc[df_all_month["kubun"] == "支出"].copy()

    if df_expense.empty:
        return {"labels": [], "data": [], "total_expense": 0}

    # 6. メンバーで絞り込み (get_index_page_dataのロジックを踏襲)
    if member != ALL_MEMBER_KEY:
        # '両方'の割り勘分を半額にする
        df_expense.loc[df_expense["paid_for"] == "両方", "money"] /= 2

        # 自分の負担分('paid_for' == member)と割り勘分('paid_for' == '両方')のみを残す
        df_expense = df_expense.loc[
            (df_expense["paid_for"] == member) | (
                df_expense["paid_for"] == "両方")
        ]

    # 7. Item (項目) ごとの合計金額を計算
    # item に ' (固定支出)' が含まれている場合があるため、集計前に除去
    df_expense['item_clean'] = df_expense['item'].str.replace(
        ' \(固定支出\)', '', regex=True)

    expense_breakdown = (
        df_expense.groupby("item_clean")["money"]
        .sum()
        .sort_values(ascending=False)
        .round()  # 金額を四捨五入して整数に戻す
        .astype(int)
    )

    # 8. Chart.js用のデータ形式に変換
    labels = expense_breakdown.index.tolist()
    data = expense_breakdown.values.tolist()
    total_expense = int(expense_breakdown.sum())

    return {
        "labels": labels,
        "data": data,
        "total_expense": total_expense
    }


# ==============================================================================
# 6. Controller Layer / Flask Routes (ルート定義)
# ==============================================================================

@app.route("/", methods=["GET"])
def index():
    today = date.today()
    try:
        year = int(request.args.get("year", today.year))
        month = int(request.args.get("month", today.month))
    except ValueError:
        year = today.year
        month = today.month

    # 選択日
    day = request.args.get("day")
    selected_date = None
    if day:
        try:
            selected_date = date(year, month, int(day))
        except Exception:
            selected_date = None

    member = request.args.get("member", ALL_MEMBER_KEY)

    # ✅ ロジックをヘルパー関数に委譲
    index_data = get_index_page_data(year, month, member)

    # 選択日の明細 (取得済みのデータからフィルタリング)
    entries_for_day = []
    if selected_date and index_data["all_entries_for_month"]:
        df = pd.DataFrame(index_data["all_entries_for_month"])
        df["d_only"] = df["date"].apply(lambda x: x.date())
        df_sel = df[df["d_only"] == selected_date]
        entries_for_day = df_sel.sort_values("date").to_dict("records")

    # 月のカレンダー
    cal = calendar.Calendar(firstweekday=6)

    # 前月と次月の計算
    current_month_date = date(year, month, 1)
    prev_month = current_month_date - relativedelta(months=1)
    next_month = current_month_date + relativedelta(months=1)

    return render_template(
        "index.html",
        year=year,
        month=month,
        member=member,
        members=[ALL_MEMBER_KEY] + MEMBERS,
        month_days=cal.monthdayscalendar(year, month),
        weekdays=["日", "月", "火", "水", "木", "金", "土"],
        today=today,
        selected_date=selected_date,
        daily_summary=index_data["daily_summary"],
        entries_for_day=entries_for_day,
        month_summary=index_data["month_summary"],
        prev_month=prev_month,
        next_month=next_month,
        active_page="calendar",
    )


@app.route("/entry", methods=["GET"])
@app.route("/entry/<int:entry_id>", methods=["GET"])
def entry_form(entry_id=None):
    entry = None
    if entry_id:
        entry = get_data_by_id(entry_id)
        if entry is None:
            flash(f"ID:{entry_id} の明細が見つかりませんでした。新規入力画面を表示します。")
            return redirect(url_for("entry_form"))

    return render_template(
        "entry.html",
        entry=dict(entry) if entry else None,
        today=date.today(),
        active_page="entry"
    )


@app.route("/add", methods=["POST"])
def add():
    try:
        # ✅ フォーム解析を共通化
        data = _parse_entry_form(request.form)
    except ValueError as e:
        flash(f"入力に誤りがあります: {e}")
        return redirect(url_for("entry_form"))

    add_data(
        data["date"], data["kubun"], data["item"],
        data["money"], data["memo"], data["paid_by"], data["paid_for"]
    )
    flash("保存しました！")

    # data["dt"] (dateオブジェクト) をリダイレクトに利用
    return redirect(url_for("index", year=data["dt"].year, month=data["dt"].month, day=data["dt"].day))


@app.route("/update_or_delete", methods=["POST"])
def update_or_delete():
    id = request.form.get("id")
    action = request.form.get("action")

    try:
        id_i = int(id)
    except Exception:
        flash("操作エラー: レコードIDが不正です。")
        return redirect(url_for("entry_form"))

    if action == "update":
        try:
            # ✅ フォーム解析を共通化
            data = _parse_entry_form(request.form)
        except ValueError as e:
            flash(f"入力に誤りがあります: {e}")
            return redirect(url_for("entry_form", entry_id=id_i))

        update_data(
            id_i, data["date"], data["kubun"], data["item"],
            data["money"], data["memo"], data["paid_by"], data["paid_for"]
        )
        flash("明細を更新しました！")

        # data["dt"] (dateオブジェクト) をリダイレクトに利用
        return redirect(url_for("index", year=data["dt"].year, month=data["dt"].month, day=data["dt"].day))

    elif action == "delete":
        # 削除の場合は日付も取得してリダイレクト先を決める
        d = request.form.get("date")
        try:
            dt = datetime.strptime(d, "%Y-%m-%d").date()
            year, month, day = dt.year, dt.month, dt.day
        except Exception:
            # 日付取得失敗時はカレンダーのトップに戻る
            year, month, day = date.today().year, date.today().month, None

        delete_data(id_i)
        flash("明細を削除しました！")
        return redirect(url_for("index", year=year, month=month, day=day))

    else:
        flash("無効な操作です。")
        return redirect(url_for("entry_form", entry_id=id_i))


@app.route("/fixed_expenses", methods=["GET"])
@app.route("/fixed_expenses/<int:entry_id>", methods=["GET"])
def fixed_expenses(entry_id=None):
    # ✅ DB関数を使い分け
    all_fixed_entries = load_all_fixed_data_list()

    edit_entry = None
    if entry_id:
        edit_entry = get_fixed_data_by_id(entry_id)
        if edit_entry is None:
            flash(f"ID:{entry_id} の固定支出が見つかりませんでした。新規入力画面を表示します。")
            return redirect(url_for("fixed_expenses"))

    today = date.today()
    today_start_of_month = date(
        today.year, today.month, 1).strftime('%Y-%m-%d')

    return render_template(
        "fixed_expense.html",
        all_fixed_entries=all_fixed_entries,
        edit_entry=dict(edit_entry) if edit_entry else None,
        members=MEMBERS,
        day_range=range(1, 29),  # 28日まで
        active_page="fixed_expense",
        today_start_of_month=today_start_of_month
    )


@app.route("/add_fixed", methods=["POST"])
def add_fixed():
    try:
        # ✅ フォーム解析を共通化
        data = _parse_fixed_expense_form(request.form)
    except ValueError as e:
        flash(f"入力に誤りがあります: {e}")
        return redirect(url_for("fixed_expenses"))

    add_fixed_data(
        data["day_of_month"], data["item"], data["money"],
        data["memo"], data["paid_by"], data["paid_for"],
        data["start_date"], data["end_date"]
    )
    flash("固定支出を保存しました！")
    return redirect(url_for("fixed_expenses"))


@app.route("/update_fixed_or_delete", methods=["POST"])
def update_fixed_or_delete():
    id = request.form.get("id")
    action = request.form.get("action")

    try:
        id_i = int(id)
    except Exception:
        flash("操作エラー: レコードIDが不正です。")
        return redirect(url_for("fixed_expenses"))

    if action == "update":
        try:
            # ✅ フォーム解析を共通化
            data = _parse_fixed_expense_form(request.form)
        except ValueError as e:
            flash(f"入力に誤りがあります: {e}")
            return redirect(url_for("fixed_expenses", entry_id=id_i))

        update_fixed_data(
            id_i, data["day_of_month"], data["item"], data["money"],
            data["memo"], data["paid_by"], data["paid_for"],
            data["start_date"], data["end_date"]
        )
        flash("固定支出を更新しました！")

    elif action == "delete":
        delete_fixed_data(id_i)
        flash("固定支出を削除しました！")

    else:
        flash("無効な操作です。")
        return redirect(url_for("fixed_expenses", entry_id=id_i))

    return redirect(url_for("fixed_expenses"))


@app.route("/settlement", methods=["GET"])
def settlement():
    today = date.today()
    try:
        year = int(request.args.get("year", today.year))
        month = int(request.args.get("month", today.month))
    except ValueError:
        year = today.year
        month = today.month

    # ✅ ロジックをヘルパー関数に委譲
    settlement_data = calculate_settlement(year, month)

    # ナビゲーションの計算
    current_month_date = date(year, month, 1)
    prev_month = current_month_date - relativedelta(months=1)
    next_month = current_month_date + relativedelta(months=1)

    return render_template(
        "settlement.html",
        **settlement_data,  # 辞書を展開してテンプレート変数として渡す
        year=year,
        month=month,
        prev_month=prev_month,
        next_month=next_month,
        active_page="settlement"
    )


@app.route("/analysis", methods=["GET"])
def analysis():
    today = date.today()

    # 1. パラメータの取得とデフォルト値の設定
    try:
        year = int(request.args.get("year", today.year))
        month = int(request.args.get("month", today.month))
    except ValueError:
        year = today.year
        month = today.month

    member = request.args.get("member", ALL_MEMBER_KEY)

    # 2. データの取得
    analysis_data = get_expense_breakdown_data(year, month, member)

    # 3. ナビゲーションの計算
    current_month_date = date(year, month, 1)
    prev_month = current_month_date - relativedelta(months=1)
    next_month = current_month_date + relativedelta(months=1)

    # 4. テンプレートに渡す
    return render_template(
        "analysis.html",
        year=year,
        month=month,
        member=member,
        members=[ALL_MEMBER_KEY] + MEMBERS,  # ['all', 'りん', 'まほ']
        chart_data_labels=analysis_data["labels"],
        chart_data_values=analysis_data["data"],
        total_expense=analysis_data["total_expense"],
        prev_month=prev_month,
        next_month=next_month,
        active_page="analysis",
    )


@app.route("/details", methods=["GET"])
def details_list():
    search_query = request.args.get("query", "").strip()

    # ✅ ロジックをヘルパー関数に委譲
    all_entries = get_all_entries_for_details(query=search_query)

    return render_template(
        "details.html",
        all_entries=all_entries,
        active_page="details",
        search_query=search_query
    )


# ==============================================================================
# 7. Custom Filters (ファイルの末尾に追加)
# ==============================================================================

def format_money_filter(value):
    """金額をカンマ区切りにするJinjaフィルター"""
    if value is None:
        return ""
    try:
        # 小数点以下を切り捨ててカンマ区切り
        return f"{int(value):,}"
    except (ValueError, TypeError):
        return str(value)


# アプリケーションにフィルターを登録
app.jinja_env.filters['format_money'] = format_money_filter


# ==============================================================================
# 8. Initialization & Run
# ==============================================================================
init_db()  # アプリケーション起動時にDBを初期化

if __name__ == "__main__":
    app.run(host='0.0.0.0', port=5000, debug=True)
