import os, sqlite3, secrets
from contextlib import contextmanager
from functools import wraps
from decimal import Decimal, InvalidOperation
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort
from werkzeug.security import generate_password_hash, check_password_hash

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()
DB_PATH = os.environ.get('DATABASE_PATH', os.path.join(APP_DIR, 'golden_exchange.sqlite3'))
USE_POSTGRES = bool(DATABASE_URL)
app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY') or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE='Lax', SESSION_COOKIE_SECURE=os.environ.get('COOKIE_SECURE','0') == '1')

TASKS = [
    ('البداية الذكية', 'تعرّف على أساسيات المنصة وتنظيم العمل.'),
    ('مهارات الملاحظة', 'تدرّب على الانتباه للتفاصيل واتخاذ القرار.'),
    ('التخطيط اليومي', 'قسّم هدفك إلى خطوات صغيرة قابلة للإنجاز.'),
    ('إدارة الوقت', 'تعلّم ترتيب الأولويات ومتابعة التقدم.'),
    ('التفكير المنطقي', 'حل تحديات بسيطة باستخدام التفكير المنظم.'),
    ('التعلّم المستمر', 'راجع المعلومات وطوّر فهمك تدريجياً.'),
    ('حل المشكلات', 'جرّب طرقاً مختلفة للوصول إلى حلول.'),
    ('الدقة والتركيز', 'أنجز خطوات قصيرة مع مراجعة النتائج.'),
    ('التعاون', 'تعرّف على مبادئ التواصل والعمل الجماعي.'),
    ('الإنجاز النهائي', 'راجع ما تعلمته وأكمل مسارك.'),
]
STEP_TITLES = ['اقرأ وصف المهمة', 'راجع التعليمات', 'نفّذ النشاط التعليمي', 'تحقق من النتيجة', 'أكمل المهمة']
POINTS_PER_STEP = 10

class PostgresCompat:
    def __init__(self, connection): self.connection = connection
    def execute(self, sql, params=()): return self.connection.execute(sql.replace('?', '%s'), params)

@contextmanager
def db():
    if USE_POSTGRES:
        import psycopg
        from psycopg.rows import dict_row
        url = DATABASE_URL
        if url.startswith('postgres://'): url = 'postgresql://' + url[len('postgres://'):]
        raw = psycopg.connect(url, row_factory=dict_row)
        con = PostgresCompat(raw)
    else:
        raw = sqlite3.connect(DB_PATH)
        raw.row_factory = sqlite3.Row
        raw.execute('PRAGMA foreign_keys=ON')
        con = raw
    try:
        yield con
        raw.commit()
    except Exception:
        raw.rollback()
        raise
    finally:
        raw.close()

def init_db():
    if USE_POSTGRES:
        ddl = [
          "CREATE TABLE IF NOT EXISTS users(id BIGSERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL, display_name TEXT NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','friend')), cash TEXT NOT NULL DEFAULT '0', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
          "CREATE TABLE IF NOT EXISTS ledger(id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, amount TEXT NOT NULL, note TEXT NOT NULL, admin_id BIGINT NOT NULL REFERENCES users(id), created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
          "CREATE TABLE IF NOT EXISTS task_choices(user_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, task_count INTEGER NOT NULL CHECK(task_count IN (5,8,10)), created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)",
          "CREATE TABLE IF NOT EXISTS task_steps(id BIGSERIAL PRIMARY KEY, task_no INTEGER NOT NULL, step_no INTEGER NOT NULL, title TEXT NOT NULL, UNIQUE(task_no,step_no))",
          "CREATE TABLE IF NOT EXISTS completed_steps(id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE, task_no INTEGER NOT NULL, step_no INTEGER NOT NULL, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, UNIQUE(user_id,task_no,step_no))",
          "CREATE TABLE IF NOT EXISTS schema_migrations(migration_key TEXT PRIMARY KEY, applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
        ]
    else:
        ddl = [
          "CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, display_name TEXT NOT NULL, password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','friend')), cash TEXT NOT NULL DEFAULT '0', created_at TEXT DEFAULT CURRENT_TIMESTAMP)",
          "CREATE TABLE IF NOT EXISTS ledger(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, amount TEXT NOT NULL, note TEXT NOT NULL, admin_id INTEGER NOT NULL REFERENCES users(id), created_at TEXT DEFAULT CURRENT_TIMESTAMP)",
          "CREATE TABLE IF NOT EXISTS task_choices(user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, task_count INTEGER NOT NULL CHECK(task_count IN (5,8,10)), created_at TEXT DEFAULT CURRENT_TIMESTAMP)",
          "CREATE TABLE IF NOT EXISTS task_steps(id INTEGER PRIMARY KEY, task_no INTEGER NOT NULL, step_no INTEGER NOT NULL, title TEXT NOT NULL, UNIQUE(task_no,step_no))",
          "CREATE TABLE IF NOT EXISTS completed_steps(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, task_no INTEGER NOT NULL, step_no INTEGER NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(user_id,task_no,step_no))",
          "CREATE TABLE IF NOT EXISTS schema_migrations(migration_key TEXT PRIMARY KEY, applied_at TEXT DEFAULT CURRENT_TIMESTAMP)"
        ]
    with db() as con:
        for statement in ddl: con.execute(statement)
        # One-time reset: legacy cash balances are not converted into points.
        migrated = con.execute("SELECT migration_key FROM schema_migrations WHERE migration_key=?", ('points_only_v1',)).fetchone()
        if not migrated:
            con.execute("UPDATE users SET cash='0'")
            con.execute("DELETE FROM ledger")
            con.execute("INSERT INTO schema_migrations(migration_key) VALUES(?)", ('points_only_v1',))
        for task_no, (title, description) in enumerate(TASKS, 1):
            for step_no, step_title in enumerate(STEP_TITLES, 1):
                con.execute('INSERT INTO task_steps(task_no,step_no,title) VALUES(?,?,?) ON CONFLICT(task_no,step_no) DO NOTHING', (task_no, step_no, f'{step_title} — {title}'))
        if not con.execute("SELECT id FROM users WHERE role='admin' LIMIT 1").fetchone():
            username=os.environ.get('ADMIN_USERNAME','admin').strip().lower()
            password=os.environ.get('ADMIN_PASSWORD','')
            if not password:
                password=secrets.token_urlsafe(18)
                print('\nGOLDEN EXCHANGE FIRST ADMIN PASSWORD (save it):', password, '\n')
            con.execute('INSERT INTO users(username,display_name,password_hash,role,cash) VALUES(?,?,?,?,?)', (username, os.environ.get('ADMIN_NAME','المدير'), generate_password_hash(password), 'admin', '0'))

def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get('user_id'): return redirect(url_for('login'))
        return fn(*args, **kwargs)
    return wrapper

def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not session.get('user_id'): return redirect(url_for('login'))
        with db() as con: user=con.execute('SELECT role FROM users WHERE id=?',(session['user_id'],)).fetchone()
        if not user or user['role']!='admin': abort(403)
        return fn(*args, **kwargs)
    return wrapper

def current_user():
    with db() as con: return con.execute('SELECT * FROM users WHERE id=?',(session['user_id'],)).fetchone()

@app.before_request
def csrf_setup():
    if 'csrf' not in session: session['csrf']=secrets.token_urlsafe(24)

@app.context_processor
def inject_globals(): return {'csrf_token':session.get('csrf')}

@app.before_request
def csrf_check():
    if request.method=='POST':
        token=request.form.get('csrf_token','')
        if not token or not secrets.compare_digest(token,session.get('csrf','')): abort(400)

@app.route('/health')
def health(): return {'status':'ok'}, 200

@app.route('/')
def index():
    return render_template('home.html', logged_in=bool(session.get('user_id')))

@app.route('/login', methods=['GET','POST'])
def login():
    if request.method=='POST':
        username=request.form.get('username','').strip().lower(); password=request.form.get('password','')
        with db() as con: user=con.execute('SELECT * FROM users WHERE username=?',(username,)).fetchone()
        if user and check_password_hash(user['password_hash'],password):
            session.clear(); session['user_id']=user['id']; session['csrf']=secrets.token_urlsafe(24)
            return redirect(url_for('dashboard'))
        flash('اسم المستخدم أو كلمة المرور غير صحيحة')
    return render_template('login.html')

@app.route('/logout', methods=['POST'])
@login_required
def logout(): session.clear(); return redirect(url_for('index'))

@app.route('/dashboard')
@login_required
def dashboard():
    u=current_user()
    with db() as con:
        choice=con.execute('SELECT task_count FROM task_choices WHERE user_id=?',(u['id'],)).fetchone()
        count=choice['task_count'] if choice else 0
        completed=con.execute('SELECT task_no,step_no FROM completed_steps WHERE user_id=?',(u['id'],)).fetchall()
        completed_set={(r['task_no'],r['step_no']) for r in completed}
        steps=con.execute('SELECT * FROM task_steps ORDER BY task_no,step_no').fetchall()
        users=con.execute("SELECT id,username,display_name,cash,created_at FROM users WHERE role='friend' ORDER BY id DESC").fetchall() if u['role']=='admin' else []
        credits=con.execute('SELECT l.*,u.display_name,u.username FROM ledger l JOIN users u ON u.id=l.user_id ORDER BY l.id DESC LIMIT 50').fetchall() if u['role']=='admin' else con.execute('SELECT * FROM ledger WHERE user_id=? ORDER BY id DESC LIMIT 20',(u['id'],)).fetchall()
    task_rows=[]
    if count:
        for no,(title,description) in enumerate(TASKS[:count],1):
            row_steps=[s for s in steps if s['task_no']==no]
            done=sum((no,s['step_no']) in completed_set for s in row_steps)
            task_rows.append({'no':no,'title':title,'description':description,'steps':row_steps,'done':done})
    points=int(Decimal(u['cash']))
    return render_template('dashboard.html',u=u,points=points,task_count=count,tasks=task_rows,users=users,credits=credits,completed_count=len(completed_set))

@app.route('/tasks/choose', methods=['POST'])
@login_required
def choose_tasks():
    if current_user()['role']=='admin': abort(403)
    try: count=int(request.form.get('task_count','0'))
    except ValueError: count=0
    if count not in (5,8,10):
        flash('اختار 5 أو 8 أو 10 مهام')
    else:
        with db() as con:
            existing=con.execute('SELECT task_count FROM task_choices WHERE user_id=?',(session['user_id'],)).fetchone()
            if existing:
                flash('سبق واخترت عدد المهام، وما فيك تغيّره بعد بدء المسار')
            else:
                con.execute('INSERT INTO task_choices(user_id,task_count) VALUES(?,?)',(session['user_id'],count))
                flash('تم اختيار مسارك. بالتوفيق!')
    return redirect(url_for('dashboard'))

@app.route('/tasks/complete', methods=['POST'])
@login_required
def complete_step():
    if current_user()['role']=='admin': abort(403)
    try: task_no=int(request.form.get('task_no','0')); step_no=int(request.form.get('step_no','0'))
    except ValueError: abort(400)
    user_record=current_user()
    with db() as con:
        choice=con.execute('SELECT task_count FROM task_choices WHERE user_id=?',(session['user_id'],)).fetchone()
        if not choice or task_no<1 or task_no>choice['task_count'] or step_no<1 or step_no>5: abort(400)
        # Steps must be completed in order, and tasks unlock sequentially.
        prior=con.execute('SELECT COUNT(*) AS n FROM completed_steps WHERE user_id=? AND (task_no<? OR (task_no=? AND step_no<?))',(session['user_id'],task_no,task_no,step_no)).fetchone()['n']
        expected=(task_no-1)*5+(step_no-1)
        if prior!=expected:
            flash('كمّل الأجزاء بالترتيب حتى تفتح الجزء التالي')
            return redirect(url_for('dashboard'))
        try:
            con.execute('INSERT INTO completed_steps(user_id,task_no,step_no) VALUES(?,?,?)',(session['user_id'],task_no,step_no))
            con.execute('UPDATE users SET cash=? WHERE id=?',(str(int(Decimal(user_record['cash']))+POINTS_PER_STEP),session['user_id']))
            flash(f'أحسنت! أُضيفت {POINTS_PER_STEP} نقاط إلى رصيدك')
        except Exception as exc:
            if 'UNIQUE' in str(exc).upper() or exc.__class__.__name__=='UniqueViolation': flash('هذا الجزء مكتمل مسبقاً')
            else: raise
    return redirect(url_for('dashboard'))

@app.route('/admin/create', methods=['POST'])
@admin_required
def create_friend():
    username=request.form.get('username','').strip().lower(); name=request.form.get('display_name','').strip(); password=request.form.get('password','')
    if len(username)<3 or len(password)<10 or not name:
        flash('تحقق من البيانات: اسم المستخدم 3 أحرف على الأقل وكلمة المرور 10 أحرف على الأقل.')
        return redirect(url_for('dashboard'))
    try:
        with db() as con: con.execute('INSERT INTO users(username,display_name,password_hash,role,cash) VALUES(?,?,?,?,?)',(username,name,generate_password_hash(password),'friend','0'))
        flash('تم إنشاء الحساب بنجاح')
    except Exception as exc:
        if isinstance(exc, sqlite3.IntegrityError) or exc.__class__.__name__=='UniqueViolation': flash('اسم المستخدم مستخدم مسبقاً')
        else: raise
    return redirect(url_for('dashboard'))

@app.route('/admin/points', methods=['POST'])
@admin_required
def add_points():
    try: amount=int(request.form.get('amount','0')); target=int(request.form.get('user_id','0'))
    except ValueError: amount=0; target=0
    if amount<1 or amount>1000000:
        flash('أدخل عدداً صحيحاً من النقاط')
        return redirect(url_for('dashboard'))
    with db() as con:
        user=con.execute("SELECT id,cash FROM users WHERE id=? AND role='friend'",(target,)).fetchone()
        if not user: flash('الحساب غير موجود'); return redirect(url_for('dashboard'))
        con.execute('UPDATE users SET cash=? WHERE id=?',(str(int(Decimal(user['cash']))+amount),target))
        con.execute('INSERT INTO ledger(user_id,amount,note,admin_id) VALUES(?,?,?,?)',(target,str(amount),'إضافة نقاط من المدير',session['user_id']))
    flash('تمت إضافة النقاط')
    return redirect(url_for('dashboard'))

@app.errorhandler(403)
def forbidden(e): return 'غير مسموح لك بتنفيذ هذا الإجراء.',403

init_db()
if __name__=='__main__': app.run(host='0.0.0.0',port=int(os.environ.get('PORT','5000')))
