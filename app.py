import os, sqlite3
from functools import wraps
from pathlib import Path
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "static" / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "change-this-secret-key-before-deploying")
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
DB_PATH = BASE_DIR / "zazoua.db"
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}

def db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS cars (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL, brand TEXT NOT NULL, model_year INTEGER,
            price TEXT NOT NULL, condition TEXT NOT NULL DEFAULT 'مستعملة',
            mileage TEXT DEFAULT '', transmission TEXT DEFAULT 'أوتوماتيك',
            fuel TEXT DEFAULT 'بنزين', color TEXT DEFAULT '', description TEXT DEFAULT '',
            image TEXT DEFAULT '', featured INTEGER DEFAULT 0, status INTEGER DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS leads (
            id INTEGER PRIMARY KEY AUTOINCREMENT, car_id INTEGER,
            customer_name TEXT NOT NULL, phone TEXT NOT NULL, message TEXT DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY(car_id) REFERENCES cars(id)
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY, value TEXT NOT NULL
        )""")
        defaults = {"store_name": "زعزوعة للسيارات", "whatsapp": "201000000000",
                    "phone": "01000000000", "address": "القاهرة، مصر",
                    "hero_title": "اختار عربيتك بثقة", "hero_text": "سيارات زيرو ومستعملة مختارة بعناية"}
        for k, v in defaults.items():
            con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
        con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('admin_hash',?)",
                    (generate_password_hash(os.environ.get("ADMIN_PASSWORD", "admin12345")),))

def settings():
    with db() as con:
        return {r["key"]: r["value"] for r in con.execute("SELECT key,value FROM settings")}

def login_required(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("admin_login", next=request.path))
        return fn(*args, **kwargs)
    return wrapped

def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS

def save_image(file):
    if not file or not file.filename:
        return ""
    if not allowed_file(file.filename):
        raise ValueError("صيغة الصورة غير مدعومة. استخدم JPG أو PNG أو WEBP.")
    import uuid
    ext = secure_filename(file.filename).rsplit(".", 1)[1].lower()
    name = f"{uuid.uuid4().hex}.{ext}"
    file.save(UPLOAD_DIR / name)
    return name

@app.context_processor
def inject_globals():
    return {"site": settings()}

@app.route("/")
def home():
    with db() as con:
        featured = con.execute("SELECT * FROM cars WHERE status=1 ORDER BY featured DESC, id DESC LIMIT 6").fetchall()
        total = con.execute("SELECT COUNT(*) FROM cars WHERE status=1").fetchone()[0]
    return render_template("index.html", cars=featured, total=total)

@app.route("/cars")
def cars():
    q = request.args.get("q", "").strip()
    condition = request.args.get("condition", "").strip()
    sql = "SELECT * FROM cars WHERE status=1"
    params = []
    if q:
        sql += " AND (title LIKE ? OR brand LIKE ? OR CAST(model_year AS TEXT) LIKE ?)"
        params += [f"%{q}%"] * 3
    if condition in ("زيرو", "مستعملة"):
        sql += " AND condition=?"
        params.append(condition)
    sql += " ORDER BY featured DESC, id DESC"
    with db() as con:
        rows = con.execute(sql, params).fetchall()
    return render_template("cars.html", cars=rows, q=q, condition=condition)

@app.route("/car/<int:car_id>")
def car_detail(car_id):
    with db() as con:
        car = con.execute("SELECT * FROM cars WHERE id=? AND status=1", (car_id,)).fetchone()
    if not car: abort(404)
    return render_template("car_detail.html", car=car)

@app.route("/about")
def about():
    return render_template("about.html")

@app.route("/contact")
def contact():
    return render_template("contact.html")

@app.post("/inquiry/<int:car_id>")
def inquiry(car_id):
    name = request.form.get("customer_name", "").strip()
    phone = request.form.get("phone", "").strip()
    message = request.form.get("message", "").strip()
    with db() as con:
        car = con.execute("SELECT * FROM cars WHERE id=? AND status=1", (car_id,)).fetchone()
        if not car: abort(404)
        if not name or not phone:
            flash("اكتب الاسم ورقم الهاتف لإرسال الطلب.", "error")
            return redirect(url_for("car_detail", car_id=car_id))
        con.execute("INSERT INTO leads(car_id,customer_name,phone,message) VALUES(?,?,?,?)",
                    (car_id, name, phone, message))
    wa = settings().get("whatsapp", "")
    text = f"مرحباً، أنا {name}. مهتم بالسيارة: {car['title']} - السعر: {car['price']} جنيه. هاتفي: {phone}. {message}"
    from urllib.parse import quote
    return redirect(f"https://wa.me/{wa}?text={quote(text)}")

@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if request.method == "POST":
        password = request.form.get("password", "")
        s = settings()
        if check_password_hash(s.get("admin_hash", ""), password):
            session["admin"] = True
            return redirect(request.args.get("next") or url_for("admin_dashboard"))
        flash("كلمة المرور غير صحيحة.", "error")
    return render_template("admin_login.html")

@app.get("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("home"))

@app.route("/admin")
@login_required
def admin_dashboard():
    with db() as con:
        cars_count = con.execute("SELECT COUNT(*) FROM cars").fetchone()[0]
        active_count = con.execute("SELECT COUNT(*) FROM cars WHERE status=1").fetchone()[0]
        leads = con.execute("""SELECT leads.*, cars.title AS car_title FROM leads
            LEFT JOIN cars ON cars.id=leads.car_id ORDER BY leads.id DESC LIMIT 12""").fetchall()
        car_rows = con.execute("SELECT * FROM cars ORDER BY id DESC").fetchall()
    return render_template("admin_dashboard.html", cars_count=cars_count,
                           active_count=active_count, leads=leads, cars=car_rows)

@app.route("/admin/cars/new", methods=["GET", "POST"])
@app.route("/admin/cars/<int:car_id>/edit", methods=["GET", "POST"])
@login_required
def admin_car_form(car_id=None):
    with db() as con:
        car = con.execute("SELECT * FROM cars WHERE id=?", (car_id,)).fetchone() if car_id else None
    if car_id and not car: abort(404)
    if request.method == "POST":
        form = request.form
        title, brand, price = form.get("title","").strip(), form.get("brand","").strip(), form.get("price","").strip()
        if not title or not brand or not price:
            flash("الاسم والماركة والسعر حقول مطلوبة.", "error")
            return redirect(request.url)
        image = car["image"] if car else ""
        try:
            uploaded = save_image(request.files.get("image"))
            if uploaded: image = uploaded
        except ValueError as e:
            flash(str(e), "error")
            return redirect(request.url)
        values = (title, brand, form.get("model_year") or None, price,
                  form.get("condition","مستعملة"), form.get("mileage",""),
                  form.get("transmission","أوتوماتيك"), form.get("fuel","بنزين"),
                  form.get("color",""), form.get("description",""), image,
                  1 if form.get("featured") else 0, 1 if form.get("status") else 0)
        with db() as con:
            if car:
                con.execute("""UPDATE cars SET title=?,brand=?,model_year=?,price=?,condition=?,
                    mileage=?,transmission=?,fuel=?,color=?,description=?,image=?,featured=?,status=? WHERE id=?""",
                    values + (car_id,))
            else:
                con.execute("""INSERT INTO cars(title,brand,model_year,price,condition,mileage,
                    transmission,fuel,color,description,image,featured,status)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", values)
        flash("تم حفظ بيانات السيارة بنجاح.", "success")
        return redirect(url_for("admin_dashboard"))
    return render_template("admin_car_form.html", car=car)

@app.post("/admin/cars/<int:car_id>/delete")
@login_required
def admin_car_delete(car_id):
    with db() as con:
        con.execute("DELETE FROM cars WHERE id=?", (car_id,))
        con.execute("UPDATE leads SET car_id=NULL WHERE car_id=?", (car_id,))
    flash("تم حذف السيارة.", "success")
    return redirect(url_for("admin_dashboard"))

@app.route("/admin/settings", methods=["GET", "POST"])
@login_required
def admin_settings():
    if request.method == "POST":
        with db() as con:
            for key in ("store_name", "whatsapp", "phone", "address", "hero_title", "hero_text"):
                con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (key, request.form.get(key, "").strip()))
            new_password = request.form.get("new_password", "").strip()
            if new_password:
                if len(new_password) < 8:
                    flash("كلمة المرور الجديدة يجب ألا تقل عن 8 أحرف.", "error")
                    return redirect(url_for("admin_settings"))
                con.execute("UPDATE settings SET value=? WHERE key='admin_hash'",
                            (generate_password_hash(new_password),))
        flash("تم تحديث إعدادات الموقع.", "success")
        return redirect(url_for("admin_settings"))
    return render_template("admin_settings.html", s=settings())

@app.errorhandler(404)
def not_found(_):
    return render_template("404.html"), 404

init_db()
if __name__ == "__main__":
    app.run(debug=True)
