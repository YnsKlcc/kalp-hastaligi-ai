"""SQLite erişim katmanı: bağlantı yönetimi, şema ve sorgular.

Tüm SQL bu modülde toplanır. main.py'de tek bir cursor.execute çağrısı
kalmaz; uç noktalar buradaki adlandırılmış fonksiyonları çağırır.

Tüm okuma fonksiyonları SÖZLÜK (dict) döndürür; anahtarlar veritabanı sütun
adlarıdır (tarih, ad, soyad, yas, cinsiyet, ..., yapay_zeka_teshisi,
risk_orani, aciklama, id). Arayüz alanlara konumla değil adla erişir.
"""

import logging
import os
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime

from klinik.ozellikler import TUM_SUTUNLAR

logger = logging.getLogger("klinik_ai.veritabani")

PROJE_KOKU = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_YOLU = os.path.join(PROJE_KOKU, "klinik_kayitlar.db")

# Başka bir istek yazma kilidini tutuyorsa bu kadar saniye beklenir.
# Varsayılan 5 sn yerine 15 sn: eşzamanlı /tahmin istekleri altında
# "database is locked" hatası yerine kısa bir bekleme tercih edilir.
DB_ZAMAN_ASIMI = 15.0

SAYFA_BOYUTU = 10

# --- Sütun eşlemesi ---------------------------------------------------------
#
# Veritabanı sütunları Türkçe, model özellikleri İngilizce adlandırılmıştır.
# Eşleme burada TEK YERDE durur; daha önce hem /kayitlar sorgusunda hem de
# PDF üretiminde ayrı ayrı elle yazılıyordu ve sıra bozulduğunda hasta
# bulguları sessizce birbirine karışabilirdi.
DB_SUTUNU = {
    "age": "yas",
    "sex": "cinsiyet",
    "cp": "cp",
    "trestbps": "tansiyon",
    "chol": "kolesterol",
    "fbs": "fbs",
    "restecg": "restecg",
    "thalch": "thalch",
    "exang": "exang",
    "oldpeak": "oldpeak",
    "slope": "slope",
    "ca": "ca",
    "thal": "thal",
}
BULGU_SUTUNLARI = [DB_SUTUNU[ozellik] for ozellik in TUM_SUTUNLAR]

# Sözlükteki model özelliği adı -> sütun adı eşlemesinin tersi. Kayıt
# sözlüğünü modelin/analizin beklediği İngilizce anahtarlara çevirmek için.
OZELLIK_ADI = {sutun: ozellik for ozellik, sutun in DB_SUTUNU.items()}


@contextmanager
def baglanti():
    """Tüm SQLite erişimleri için tek giriş noktası.

    Neden gerekli: sqlite3'te `with sqlite3.connect(...) as conn` bloğu
    YALNIZCA transaction'ı yönetir (başarıda commit, hatada rollback);
    bağlantının kendisini KAPATMAZ. Bağlantı çöp toplayıcı çalışana kadar
    açık kalır, dosya tanıtıcıları ve yazma kilitleri birikir ve çoklu
    istek altında sunucu "database is locked" ile kilitlenir.

    İki katmanlı yapı bunu kesin olarak çözer:
        closing(...)  -> hata olsa da olmasa da bağlantıyı kapatır
        with conn     -> başarıda commit, istisnada rollback

    row_factory = sqlite3.Row: satırlar konum yerine SÜTUN ADIYLA okunur.
    Eskiden API konumsal diziler döndürüyordu ve arayüzde elle yazılmış bir
    indeks tablosu (tarih: 0, ad: 1, ...) vardı; SELECT sırası değiştiğinde
    hasta adı ile teşhis sütunu sessizce yer değiştirebilirdi.
    """
    with closing(sqlite3.connect(DB_YOLU, timeout=DB_ZAMAN_ASIMI)) as conn:
        conn.row_factory = sqlite3.Row
        with conn:
            yield conn


# --- Şema -------------------------------------------------------------------
#
# CREATE TABLE ifadeleri YALNIZCA tablo hiç yokken (yeni kurulum) çalışır ve
# NOT NULL kısıtlarını içerir. Var olan bir veritabanına dokunmazlar; onun
# şeması aşağıdaki _sema_guncelle() ile, kayıt kaybetmeden, ALTER TABLE ile
# tamamlanır.

HASTA_TABLOSU = """
    CREATE TABLE IF NOT EXISTS hasta_gecmisi (
        id                 INTEGER PRIMARY KEY AUTOINCREMENT,
        tarih              TEXT    NOT NULL,
        ad                 TEXT    NOT NULL,
        soyad              TEXT    NOT NULL,
        yas                REAL    NOT NULL,
        cinsiyet           TEXT    NOT NULL,
        cp                 TEXT    NOT NULL,
        tansiyon           REAL    NOT NULL,
        kolesterol         REAL    NOT NULL,
        fbs                TEXT    NOT NULL,
        restecg            TEXT    NOT NULL,
        thalch             REAL    NOT NULL,
        exang              TEXT    NOT NULL,
        oldpeak            REAL    NOT NULL,
        slope              TEXT    NOT NULL,
        ca                 REAL    NOT NULL,
        thal               TEXT    NOT NULL,
        yapay_zeka_teshisi TEXT    NOT NULL,
        risk_orani         REAL    NOT NULL,
        aciklama           TEXT    NOT NULL
    )
"""

GERIBILDIRIM_TABLOSU = """
    CREATE TABLE IF NOT EXISTS geribildirimler (
        id              INTEGER PRIMARY KEY AUTOINCREMENT,
        hasta_id        INTEGER NOT NULL REFERENCES hasta_gecmisi(id) ON DELETE CASCADE,
        orijinal_teshis TEXT    NOT NULL,
        doktor_karari   TEXT    NOT NULL,
        tarih           TEXT    NOT NULL
    )
"""

# Uygulamanın beklediği sütunlar (id hariç) ve türleri. Var olan bir
# veritabanında bunlardan biri eksikse ALTER TABLE ADD COLUMN ile eklenir.
BEKLENEN_SUTUNLAR = {
    "hasta_gecmisi": {
        "tarih": "TEXT", "ad": "TEXT", "soyad": "TEXT",
        "yas": "REAL", "cinsiyet": "TEXT", "cp": "TEXT",
        "tansiyon": "REAL", "kolesterol": "REAL", "fbs": "TEXT",
        "restecg": "TEXT", "thalch": "REAL", "exang": "TEXT",
        "oldpeak": "REAL", "slope": "TEXT", "ca": "REAL", "thal": "TEXT",
        "yapay_zeka_teshisi": "TEXT", "risk_orani": "REAL", "aciklama": "TEXT",
    },
    "geribildirimler": {
        "hasta_id": "INTEGER", "orijinal_teshis": "TEXT",
        "doktor_karari": "TEXT", "tarih": "TEXT",
    },
}


def hazirla() -> None:
    """Şemayı oluşturur ve var olan veritabanını KAYIT KAYBETMEDEN günceller."""
    with baglanti() as conn:
        # WAL (Write-Ahead Logging): okuyucular yazıcıyı, yazıcı da okuyucuları
        # bloklamaz. Ayar veritabanı dosyasına kalıcı yazılır.
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(HASTA_TABLOSU)
        conn.execute(GERIBILDIRIM_TABLOSU)

    _sema_guncelle()


def _eksik_sutunlar(conn: sqlite3.Connection) -> dict[str, list[tuple[str, str]]]:
    """Her tablo için beklenip de var olmayan (sütun, tür) çiftlerini bulur.

    Salt okunur bir denetimdir; hiçbir şeyi değiştirmez. Tablo adları bu
    modüldeki sabitlerden gelir, kullanıcı girdisi değildir.
    """
    eksikler: dict[str, list[tuple[str, str]]] = {}
    for tablo, beklenen in BEKLENEN_SUTUNLAR.items():
        mevcut = {s["name"] for s in conn.execute(f"PRAGMA table_info({tablo})")}
        eksik = [(ad, tur) for ad, tur in beklenen.items() if ad not in mevcut]
        if eksik:
            eksikler[tablo] = eksik
    return eksikler


def _yedek_al() -> str:
    """Veritabanının zaman damgalı, tutarlı bir kopyasını alır.

    Dosya kopyalamak yerine SQLite'ın kendi yedekleme arayüzü kullanılır:
    WAL modunda bir .db dosyasını elle kopyalamak, henüz ana dosyaya
    işlenmemiş yazımları içermeyen eksik bir kopya üretebilir.
    """
    yol = f"{DB_YOLU}.sema-yedegi-{datetime.now():%Y%m%d-%H%M%S}"
    with closing(sqlite3.connect(DB_YOLU, timeout=DB_ZAMAN_ASIMI)) as kaynak, \
            closing(sqlite3.connect(yol)) as hedef:
        kaynak.backup(hedef)
    return yol


def _sema_guncelle() -> None:
    """Var olan veritabanının şemasını eksik sütunları ekleyerek tamamlar.

    YIKICI İŞLEM YAPMAZ: tablo silinmez, yeniden adlandırılmaz, satır
    taşınmaz veya atlanmaz. Eski sürüm, kısıtsız tabloyu NOT NULL'lu yeni bir
    tabloya kopyalayıp eskisini DROP ediyordu; bu yüzden NULL içeren satırlar
    sessizce kayboluyor, kaynak muayenesi taşınmayan geri bildirimler siliniyordu.

    Şimdi yalnızca eksik sütun varsa (ve yalnızca o durumda) önce yedek alınır,
    sonra ALTER TABLE ... ADD COLUMN çalışır. SQLite, var olan bir sütuna sonradan
    NOT NULL ekleyemez ve NOT NULL sütun eklemek için varsayılan değer ister;
    bu yüzden eklenen sütunlar boş değer kabul eder. Sonuç olarak NOT NULL
    güvencesi yalnızca yeni kurulan veritabanlarında vardır. Eski kayıtlardaki
    boş değerler okuma katmanında (bkz. _satir_sozluge ve klinik.rapor) çökmeden
    işlenir; yeni yazımları ise Pydantic şeması (klinik.ozellikler) doğrular.
    """
    with baglanti() as conn:
        eksikler = _eksik_sutunlar(conn)

    if not eksikler:
        return

    yedek = _yedek_al()
    logger.warning("Eski sema saptandi, eksik sutunlar eklenecek. Yedek alindi: %s", yedek)

    with baglanti() as conn:
        for tablo, sutunlar in eksikler.items():
            for ad, tur in sutunlar:
                # Sütun/tür adları BEKLENEN_SUTUNLAR sabitinden gelir.
                conn.execute(f"ALTER TABLE {tablo} ADD COLUMN {ad} {tur}")
                logger.warning("Sutun eklendi: %s.%s (%s)", tablo, ad, tur)


# --- Okuma yardımcıları ------------------------------------------------------


def _risk_sayisi(ham: object) -> float | None:
    """risk_orani sütununu SAYIYA çevirir; çözülemezse None.

    Eski kayıtlarda değer "%73.20" biçiminde METİN olarak durur (eski
    sürüm yüzde işaretiyle birlikte saklıyordu); yeni kayıtlar sayıdır.
    Dönüşüm tek yerde, okuma sırasında yapılır; böylece veritabanındaki
    eski satırlara dokunmaya gerek kalmaz ve arayüz her zaman sayı alır.
    """
    if ham is None:
        return None
    if isinstance(ham, (int, float)):
        return float(ham)
    try:
        return float(str(ham).replace("%", "").replace(",", ".").strip())
    except ValueError:
        return None


def _satir_sozluge(satir: sqlite3.Row) -> dict:
    """Bir hasta_gecmisi satırını sözlüğe çevirir ve risk_orani'nı sayıya normalleştirir."""
    kayit = dict(satir)
    kayit["risk_orani"] = _risk_sayisi(kayit.get("risk_orani"))
    return kayit


def kayit_bulgulari(kayit: dict) -> dict:
    """Kayıt sözlüğünden model/analiz için İngilizce anahtarlı bulgu sözlüğü çıkarır.

    {"yas": 60, "cinsiyet": "Male", ...} -> {"age": 60, "sex": "Male", ...}
    """
    return {ozellik: kayit.get(sutun) for ozellik, sutun in DB_SUTUNU.items()}


# --- Yazma ------------------------------------------------------------------


def muayene_kaydet(ad: str, soyad: str, bulgular: dict,
                   teshis: str, risk_orani: float, aciklama: str) -> int:
    """Yeni muayeneyi yazar ve kayıt id'sini döndürür."""
    sutunlar = ["tarih", "ad", "soyad", *BULGU_SUTUNLARI,
                "yapay_zeka_teshisi", "risk_orani", "aciklama"]
    degerler = [
        datetime.now().strftime("%Y-%m-%d %H:%M"), ad, soyad,
        *[bulgular[ozellik] for ozellik in TUM_SUTUNLAR],
        teshis, risk_orani, aciklama,
    ]
    yer_tutucu = ", ".join("?" * len(sutunlar))

    with baglanti() as conn:
        imlec = conn.execute(
            f"INSERT INTO hasta_gecmisi ({', '.join(sutunlar)}) VALUES ({yer_tutucu})",
            degerler,
        )
        return imlec.lastrowid


def muayene_var_mi(hasta_id: int) -> bool:
    with baglanti() as conn:
        return conn.execute(
            "SELECT 1 FROM hasta_gecmisi WHERE id = ?", (hasta_id,)
        ).fetchone() is not None


def geribildirim_kaydet(hasta_id: int, orijinal_teshis: str, doktor_karari: str) -> None:
    with baglanti() as conn:
        conn.execute(
            "INSERT INTO geribildirimler (hasta_id, orijinal_teshis, doktor_karari, tarih) "
            "VALUES (?, ?, ?, ?)",
            (hasta_id, orijinal_teshis, doktor_karari,
             datetime.now().strftime("%Y-%m-%d %H:%M")),
        )


# --- Okuma ------------------------------------------------------------------


def muayene_getir(hasta_id: int) -> dict | None:
    """Tek bir muayeneyi sözlük olarak döndürür; yoksa None."""
    with baglanti() as conn:
        satir = conn.execute(
            "SELECT * FROM hasta_gecmisi WHERE id = ?", (hasta_id,)
        ).fetchone()
    return _satir_sozluge(satir) if satir else None


def muayene_sayfasi(sayfa: int) -> dict:
    """Kayıtları sayfalı olarak döndürür (en yeni önce)."""
    sayfa = max(1, sayfa)
    with baglanti() as conn:
        toplam = conn.execute("SELECT COUNT(*) AS n FROM hasta_gecmisi").fetchone()["n"]
        satirlar = conn.execute(
            "SELECT * FROM hasta_gecmisi ORDER BY id DESC LIMIT ? OFFSET ?",
            (SAYFA_BOYUTU, (sayfa - 1) * SAYFA_BOYUTU),
        ).fetchall()

    return {
        "son_muayeneler": [_satir_sozluge(s) for s in satirlar],
        "toplam_sayfa": max(1, (toplam + SAYFA_BOYUTU - 1) // SAYFA_BOYUTU),
        "aktif_sayfa": sayfa,
    }


def istatistikler() -> dict:
    """Gösterge panelinin grafiklerini besleyen toplu sayımlar."""
    with baglanti() as conn:
        risk = conn.execute(
            "SELECT yapay_zeka_teshisi AS teshis, COUNT(*) AS adet "
            "FROM hasta_gecmisi GROUP BY yapay_zeka_teshisi"
        ).fetchall()

        # WHERE yas IS NOT NULL: eski kayıtlarda yaş boş olabilir (bu kayıtlar
        # artık silinmiyor). Boş yaş CASE'in ELSE koluna düşüp "55 Yaş Üstü"
        # sayılmasın diye gruplamadan dışlanır.
        yas = conn.execute("""
            SELECT
                CASE
                    WHEN yas < 40 THEN '40 Yaş Altı'
                    WHEN yas <= 55 THEN '40-55 Yaş Arası'
                    ELSE '55 Yaş Üstü'
                END AS grup,
                SUM(CASE WHEN yapay_zeka_teshisi LIKE '%Riskli%'  THEN 1 ELSE 0 END) AS riskli,
                SUM(CASE WHEN yapay_zeka_teshisi LIKE '%Sağlıklı%' THEN 1 ELSE 0 END) AS saglikli
            FROM hasta_gecmisi
            WHERE yas IS NOT NULL
            GROUP BY grup
        """).fetchall()

    return {
        "risk_dagilimi": [dict(s) for s in risk],
        "yas_dagilimi": [dict(s) for s in yas],
    }


def geribildirim_listesi() -> list[dict]:
    """Geri bildirimleri hasta adıyla birlikte döndürür (en yeni önce).

    LEFT JOIN: kaynak muayenesi bulunamayan (öksüz) geri bildirimler listeden
    kaybolmaz; ad/soyad None gelir ve arayüz bunu "BİLİNMİYOR" olarak gösterir.
    """
    with baglanti() as conn:
        satirlar = conn.execute("""
            SELECT g.tarih, g.hasta_id, h.ad, h.soyad,
                   g.orijinal_teshis, g.doktor_karari
            FROM geribildirimler g
            LEFT JOIN hasta_gecmisi h ON g.hasta_id = h.id
            ORDER BY g.id DESC
        """).fetchall()
    return [dict(s) for s in satirlar]
