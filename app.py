import sqlite3
import calendar
from datetime import datetime, date
from functools import wraps

from flask import Flask, render_template, request, redirect, url_for, session, flash
from werkzeug.security import generate_password_hash, check_password_hash

import database

app = Flask(__name__)
app.secret_key = 'dev-secret-key-please-change-in-production'

FIXED_CATEGORIES = [
    'Food', 'Rent', 'Transport', 'Entertainment',
    'Healthcare', 'Shopping', 'Utilities', 'Education', 'Other'
]


def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated


@app.context_processor
def inject_supervised():
    if 'user_id' not in session:
        return {}
    conn = database.get_db()
    supervised = conn.execute('''
        SELECT u.id, u.username FROM supervisors s
        JOIN users u ON s.owner_id = u.id
        WHERE s.supervisor_id = ?
    ''', (session['user_id'],)).fetchall()
    conn.close()
    return {'supervised_users': [dict(r) for r in supervised]}


def _get_user_categories(user_id, conn):
    placeholders = ','.join('?' * len(FIXED_CATEGORIES))
    params = [user_id] + FIXED_CATEGORIES
    custom = conn.execute(
        f'SELECT DISTINCT category FROM expenses WHERE user_id = ? AND category NOT IN ({placeholders})',
        params
    ).fetchall()
    custom_cats = [r['category'] for r in custom]
    return FIXED_CATEGORIES[:-1] + custom_cats + ['Other']


# ---------- Auth ----------

@app.route('/')
def index():
    if 'user_id' in session:
        return redirect(url_for('dashboard'))
    return redirect(url_for('login'))


@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '')

        if not username or not email or not password:
            flash('All fields are required.', 'danger')
            return render_template('register.html')

        conn = database.get_db()
        try:
            conn.execute(
                'INSERT INTO users (username, email, password_hash) VALUES (?, ?, ?)',
                (username, email, generate_password_hash(password))
            )
            conn.commit()
            flash('Account created! Please log in.', 'success')
            return redirect(url_for('login'))
        except sqlite3.IntegrityError:
            flash('Username or email already taken.', 'danger')
        finally:
            conn.close()

    return render_template('register.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')

        conn = database.get_db()
        user = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
        conn.close()

        if user and check_password_hash(user['password_hash'], password):
            session['user_id'] = user['id']
            session['username'] = user['username']
            return redirect(url_for('dashboard'))

        flash('Invalid username or password.', 'danger')

    return render_template('login.html')


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


# ---------- Dashboard ----------

def _build_dashboard_data(owner_id):
    now = datetime.now()
    month, year = now.month, now.year

    conn = database.get_db()

    recent_expenses = conn.execute('''
        SELECT * FROM expenses
        WHERE user_id = ? AND strftime('%m', date) = ? AND strftime('%Y', date) = ?
        ORDER BY date DESC
    ''', (owner_id, f'{month:02d}', str(year))).fetchall()

    spending_rows = conn.execute('''
        SELECT category, SUM(amount) as total FROM expenses
        WHERE user_id = ? AND strftime('%m', date) = ? AND strftime('%Y', date) = ?
        GROUP BY category
    ''', (owner_id, f'{month:02d}', str(year))).fetchall()

    budgets = conn.execute(
        'SELECT * FROM budgets WHERE user_id = ? AND month = ? AND year = ?',
        (owner_id, month, year)
    ).fetchall()

    conn.close()

    spending_dict = {r['category']: r['total'] for r in spending_rows}
    total_spent = sum(spending_dict.values())

    pie_labels = list(spending_dict.keys())
    pie_data = list(spending_dict.values())

    budget_categories = [b['category'] for b in budgets]
    budget_limits = [b['monthly_limit'] for b in budgets]
    budget_actuals = [spending_dict.get(b['category'], 0) for b in budgets]

    return dict(
        recent_expenses=recent_expenses,
        pie_labels=pie_labels,
        pie_data=pie_data,
        budget_categories=budget_categories,
        budget_limits=budget_limits,
        budget_actuals=budget_actuals,
        total_spent=total_spent,
        month_name=calendar.month_name[month],
        month=month,
        year=year,
    )


@app.route('/dashboard')
@login_required
def dashboard():
    data = _build_dashboard_data(session['user_id'])
    return render_template('dashboard.html', is_own=True, target_user=None, **data)


@app.route('/view/<username>')
@login_required
def view_user(username):
    conn = database.get_db()
    target = conn.execute('SELECT * FROM users WHERE username = ?', (username,)).fetchone()
    if not target:
        conn.close()
        flash('User not found.', 'danger')
        return redirect(url_for('dashboard'))

    rel = conn.execute(
        'SELECT 1 FROM supervisors WHERE owner_id = ? AND supervisor_id = ?',
        (target['id'], session['user_id'])
    ).fetchone()
    conn.close()

    if not rel:
        flash('You are not a supervisor for that user.', 'danger')
        return redirect(url_for('dashboard'))

    data = _build_dashboard_data(target['id'])
    return render_template('dashboard.html', is_own=False, target_user=dict(target), **data)


# ---------- Expenses ----------

@app.route('/expenses', methods=['GET', 'POST'])
@login_required
def expenses():
    conn = database.get_db()
    all_categories = _get_user_categories(session['user_id'], conn)

    if request.method == 'POST':
        amount = request.form.get('amount', '').strip()
        category = request.form.get('category', '').strip()
        custom_category = request.form.get('custom_category', '').strip()
        description = request.form.get('description', '').strip()
        date_str = request.form.get('date', '').strip()

        if category == 'Other' and custom_category:
            category = custom_category

        try:
            amount = float(amount)
            if amount <= 0:
                raise ValueError
        except ValueError:
            flash('Enter a valid positive amount.', 'danger')
            all_expenses = conn.execute(
                'SELECT * FROM expenses WHERE user_id = ? ORDER BY date DESC',
                (session['user_id'],)
            ).fetchall()
            conn.close()
            return render_template('expenses.html', expenses=all_expenses,
                                   categories=all_categories, fixed=FIXED_CATEGORIES)

        if not date_str:
            date_str = date.today().isoformat()

        conn.execute(
            'INSERT INTO expenses (user_id, amount, category, description, date) VALUES (?, ?, ?, ?, ?)',
            (session['user_id'], amount, category, description, date_str)
        )
        conn.commit()
        flash('Expense added.', 'success')
        conn.close()
        return redirect(url_for('expenses'))

    all_expenses = conn.execute(
        'SELECT * FROM expenses WHERE user_id = ? ORDER BY date DESC',
        (session['user_id'],)
    ).fetchall()
    conn.close()
    return render_template('expenses.html', expenses=all_expenses,
                           categories=all_categories, fixed=FIXED_CATEGORIES)


@app.route('/expenses/delete/<int:expense_id>', methods=['POST'])
@login_required
def delete_expense(expense_id):
    conn = database.get_db()
    conn.execute('DELETE FROM expenses WHERE id = ? AND user_id = ?',
                 (expense_id, session['user_id']))
    conn.commit()
    conn.close()
    flash('Expense deleted.', 'success')
    return redirect(url_for('expenses'))


# ---------- Budget ----------

@app.route('/budget', methods=['GET', 'POST'])
@login_required
def budget():
    now = datetime.now()
    month, year = now.month, now.year

    conn = database.get_db()
    all_categories = _get_user_categories(session['user_id'], conn)

    if request.method == 'POST':
        category = request.form.get('category', '').strip()
        custom_category = request.form.get('custom_category', '').strip()
        limit_str = request.form.get('limit', '').strip()

        if category == 'Other' and custom_category:
            category = custom_category

        try:
            limit = float(limit_str)
            if limit <= 0:
                raise ValueError
        except ValueError:
            flash('Enter a valid positive budget limit.', 'danger')
            conn.close()
            return redirect(url_for('budget'))

        conn.execute('''
            INSERT INTO budgets (user_id, category, monthly_limit, month, year)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id, category, month, year)
            DO UPDATE SET monthly_limit = excluded.monthly_limit
        ''', (session['user_id'], category, limit, month, year))
        conn.commit()
        flash(f'Budget set for {category}.', 'success')
        conn.close()
        return redirect(url_for('budget'))

    budgets = conn.execute(
        'SELECT * FROM budgets WHERE user_id = ? AND month = ? AND year = ?',
        (session['user_id'], month, year)
    ).fetchall()
    conn.close()

    return render_template('budget.html', budgets=budgets, categories=all_categories,
                           fixed=FIXED_CATEGORIES, month_name=calendar.month_name[month], year=year)


@app.route('/budget/delete/<int:budget_id>', methods=['POST'])
@login_required
def delete_budget(budget_id):
    conn = database.get_db()
    conn.execute('DELETE FROM budgets WHERE id = ? AND user_id = ?',
                 (budget_id, session['user_id']))
    conn.commit()
    conn.close()
    flash('Budget removed.', 'success')
    return redirect(url_for('budget'))


# ---------- Supervisors ----------

@app.route('/supervisors', methods=['GET', 'POST'])
@login_required
def supervisors():
    conn = database.get_db()

    if request.method == 'POST':
        action = request.form.get('action')

        if action == 'search':
            query = request.form.get('username', '').strip()
            results = []
            if query:
                results = conn.execute(
                    'SELECT id, username FROM users WHERE username LIKE ? AND id != ?',
                    (f'%{query}%', session['user_id'])
                ).fetchall()
            my_supervisors, supervised = _get_supervisor_lists(session['user_id'], conn)
            conn.close()
            return render_template('supervisors.html',
                                   search_results=[dict(r) for r in results],
                                   my_supervisors=my_supervisors,
                                   supervised=supervised,
                                   search_query=query)

        elif action == 'add':
            supervisor_id = request.form.get('supervisor_id')
            try:
                conn.execute(
                    'INSERT INTO supervisors (owner_id, supervisor_id) VALUES (?, ?)',
                    (session['user_id'], int(supervisor_id))
                )
                conn.commit()
                flash('Supervisor added.', 'success')
            except sqlite3.IntegrityError:
                flash('That user is already your supervisor.', 'warning')

        elif action == 'remove':
            supervisor_id = request.form.get('supervisor_id')
            conn.execute(
                'DELETE FROM supervisors WHERE owner_id = ? AND supervisor_id = ?',
                (session['user_id'], int(supervisor_id))
            )
            conn.commit()
            flash('Supervisor removed.', 'success')

        conn.close()
        return redirect(url_for('supervisors'))

    my_supervisors, supervised = _get_supervisor_lists(session['user_id'], conn)
    conn.close()
    return render_template('supervisors.html',
                           my_supervisors=my_supervisors,
                           supervised=supervised,
                           search_results=[],
                           search_query='')


def _get_supervisor_lists(user_id, conn):
    my_supervisors = conn.execute('''
        SELECT u.id, u.username FROM supervisors s
        JOIN users u ON s.supervisor_id = u.id
        WHERE s.owner_id = ?
    ''', (user_id,)).fetchall()

    supervised = conn.execute('''
        SELECT u.id, u.username FROM supervisors s
        JOIN users u ON s.owner_id = u.id
        WHERE s.supervisor_id = ?
    ''', (user_id,)).fetchall()

    return [dict(r) for r in my_supervisors], [dict(r) for r in supervised]


if __name__ == '__main__':
    database.init_db()
    app.run(debug=True)
