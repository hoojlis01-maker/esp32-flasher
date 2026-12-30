#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# May chu nhac YouTube cho ESP32 (chay tren Termux / may tinh).
# Chi dung thu vien co san cua Python. Can cai: yt-dlp va ffmpeg.
#
# Cach chay:  python ytserver.py
# ESP32 se tu tim may chu nay trong cung mang WiFi (goi UDP cong 8765).

import hmac
import os
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8765
AM_HZ = 22050            # toc do am thanh gui cho ESP32 (mono, 16-bit)
AM_TRUOC = 15            # gui am thanh truoc hinh 15 khung (~1 giay) de ESP32 co dem khi mang khung
SO_KET_QUA = 50          # so ket qua moi lan tim
TOC_DO_MP3 = "128k"      # 128k cho giong bo giai ma tren ESP32

YTDLP = shutil.which("yt-dlp") or "yt-dlp"
FFMPEG = shutil.which("ffmpeg") or "ffmpeg"
ANH_NHO = {}             # nho dem anh thu nho: ma video -> du lieu JPEG


def doc_ma():
    """Ma bao ve: doc tu ma_server.txt canh file nay; chua co thi tao ngau nhien."""
    duong = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ma_server.txt")
    try:
        with open(duong, encoding="utf-8-sig") as f:
            ma = f.read().strip()
        if ma:
            return ma
    except FileNotFoundError:
        pass
    ma = "".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(10))
    with open(duong, "w", encoding="utf-8") as f:
        f.write(ma + "\n")
    return ma


MA = doc_ma()


def chay(lenh, gioi_han):
    return subprocess.run(lenh, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=gioi_han)


def them_js():
    """Ban yt-dlp moi can bo chay JavaScript (node). Tu dong them neu co."""
    try:
        if shutil.which("node"):
            tro_giup = chay([YTDLP, "--help"], 20).stdout
            if "--js-runtimes" in tro_giup:
                return ["--js-runtimes", "node"]
    except Exception:
        pass
    return []


JS = them_js()


def doc_du(f, n):
    """Doc du n byte (hoac den het du lieu)."""
    buf = b""
    while len(buf) < n:
        c = f.read(n - len(buf))
        if not c:
            break
        buf += c
    return buf


class DocJpeg:
    """Tach tung anh JPEG ra khoi luong MJPEG (bat dau FFD8, ket thuc FFD9)."""

    def __init__(self, f):
        self.f = f
        self.b = bytearray()

    def tiep(self):
        while True:
            i = self.b.find(b"\xff\xd8")
            if i > 0:
                del self.b[:i]
                i = 0
            if i == 0:
                j = self.b.find(b"\xff\xd9", 2)
                if j >= 0:
                    anh = bytes(self.b[:j + 2])
                    del self.b[:j + 2]
                    return anh
            elif len(self.b) > 1:
                del self.b[:-1]
            c = self.f.read1(65536)
            if not c:
                return None
            self.b += c


def ghep_luong(luong_hinh, luong_tieng, fps, ghi):
    """Gui xen ke: am thanh di truoc hinh AM_TRUOC khung. Moi khung hinh kem
    dung 1 khung am thanh (AM_HZ / fps mau)."""
    kich_thuoc = 2 * (AM_HZ // fps)

    def goi(loai, du_lieu):
        ghi(struct.pack("<BI", loai, len(du_lieu)) + du_lieu)

    for _ in range(AM_TRUOC):
        a = doc_du(luong_tieng, kich_thuoc)
        if len(a) == kich_thuoc:
            goi(2, a)
    doc = DocJpeg(luong_hinh)
    while True:
        anh = doc.tiep()
        if anh is None:
            break
        goi(1, anh)
        a = doc_du(luong_tieng, kich_thuoc)
        if len(a) == kich_thuoc:
            goi(2, a)


def cat_utf8(chuoi, so_byte):
    return chuoi.encode("utf-8")[:so_byte].decode("utf-8", errors="ignore")


def lay_anh_nho(vid):
    """Tai anh bia tu YouTube, thu nho 64x32 (JPEG co ban). Tra ve bytes hoac None."""
    data = ANH_NHO.get(vid)
    if data:
        return data
    goc = None
    for ten in ("mqdefault", "default"):
        try:
            req = urllib.request.Request(
                "https://i.ytimg.com/vi/%s/%s.jpg" % (vid, ten),
                headers={"User-Agent": "Mozilla/5.0"})
            goc = urllib.request.urlopen(req, timeout=10).read()
            break
        except Exception:
            goc = None
    if not goc:
        return None
    try:
        kq = subprocess.run(
            [FFMPEG, "-loglevel", "error", "-i", "pipe:0",
             "-vf", "scale=64:36:force_original_aspect_ratio=increase,crop=64:32",
             "-frames:v", "1", "-q:v", "6", "-pix_fmt", "yuvj420p",
             "-f", "mjpeg", "pipe:1"],
            input=goc, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
    except Exception:
        return None
    data = kq.stdout
    if not data:
        return None
    if len(ANH_NHO) >= 300:
        ANH_NHO.pop(next(iter(ANH_NHO)))
    ANH_NHO[vid] = data
    return data


def lam_nong_anh(ds_ma):
    """Tai san anh nho cho ket qua tim kiem, de ESP32 lay la co ngay."""
    try:
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(lay_anh_nho, ds_ma))
    except Exception as e:
        print("Loi tai anh nho:", e)


NGUON_NHO = {}   # ma video -> (link nhac, thoi diem lay)


class Xuly(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"   # ket thuc bang dong ket noi (ESP32 doc cho den het)

    def log_message(self, fmt, *args):
        print("[%s] %s" % (self.client_address[0], fmt % args))

    def tra_loi_loi(self, ma, noi_dung):
        data = noi_dung.encode("utf-8")
        self.send_response(ma)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(url.query)
        gui = self.headers.get("X-Key", "").encode("utf-8", "replace")
        if url.path != "/" and not hmac.compare_digest(gui, MA.encode("utf-8")):
            time.sleep(1)               # lam cham viec do ma
            self.tra_loi_loi(403, "sai ma\n")
            return
        try:
            if url.path == "/search":
                self.tim(q.get("q", [""])[0])
            elif url.path == "/play":
                self.phat(q.get("id", [""])[0], q.get("ss", ["0"])[0])
            elif url.path == "/thumb":
                self.anh_nho(q.get("id", [""])[0])
            elif url.path == "/av":
                self.hinh_tieng(q.get("id", [""])[0], q.get("fps", ["15"])[0])
            elif url.path == "/video":
                self.video(q.get("id", [""])[0], q.get("fps", ["15"])[0])
            elif url.path == "/":
                self.tra_loi_loi(200, "May chu nhac YouTube v10 dang chay\n")
            else:
                self.tra_loi_loi(404, "khong co\n")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            print("LOI:", e)
            try:
                self.tra_loi_loi(500, "loi: %s\n" % e)
            except Exception:
                pass

    def tim(self, tu_khoa):
        tu_khoa = tu_khoa.strip()[:80]
        if not tu_khoa:
            self.tra_loi_loi(400, "thieu tu khoa\n")
            return
        print("Tim:", tu_khoa)
        lenh = [YTDLP] + JS + ["--flat-playlist", "--no-warnings", "--print",
                               "%(id)s\t%(duration)s\t%(channel,uploader)s\t%(title)s",
                               "ytsearch%d:%s" % (SO_KET_QUA, tu_khoa)]
        kq = chay(lenh, 45)
        dong = []
        for ln in kq.stdout.splitlines():
            phan = ln.split("\t", 3)
            if len(phan) < 4:
                continue
            vid, thoi_luong, kenh, tieu_de = phan
            kenh = cat_utf8(" ".join(kenh.split()), 22)
            if kenh in ("NA", "None"):
                kenh = ""
            if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                continue
            try:
                giay = int(float(thoi_luong))
            except ValueError:
                continue            # bo qua phat truc tiep (khong co thoi luong)
            tieu_de = cat_utf8(" ".join(tieu_de.split()), 80)
            dong.append("%s\t%d\t%s\t%s" % (vid, giay, tieu_de, kenh))
        if not dong:
            print(kq.stderr[-500:])
            self.tra_loi_loi(500, "khong tim duoc\n")
            return
        threading.Thread(target=lam_nong_anh,
                         args=([d.split("\t", 1)[0] for d in dong][:8],),
                         daemon=True).start()
        self.tra_loi_loi(200, "\n".join(dong) + "\n")

    def anh_nho(self, vid):
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
            self.tra_loi_loi(400, "ma video sai\n")
            return
        data = lay_anh_nho(vid)
        if not data:
            self.tra_loi_loi(404, "khong co anh\n")
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def hinh_tieng(self, vid, fps):
        """Video YouTube co tieng: gop anh JPEG 320x240 va am thanh PCM thanh 1 luong.
        Moi goi: 1 byte loai (1 = anh, 2 = am thanh) + 4 byte do dai + du lieu."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
            self.tra_loi_loi(400, "ma video sai\n")
            return
        try:
            fps = int(fps)
        except ValueError:
            fps = 15
        if fps < 5 or fps > 30 or AM_HZ % fps:
            fps = 15
        print("Video co tieng:", vid, fps, "fps")
        chon = "(bv*[height<=360][vcodec^=avc1]/bv*[height<=360]/bv*)+ba/b"
        lenh = [YTDLP] + JS + ["-f", chon, "-g", "--no-warnings",
                               "https://www.youtube.com/watch?v=" + vid]
        kq = chay(lenh, 100)
        dong = kq.stdout.strip().splitlines()
        if not dong:
            print(kq.stderr[-500:])
            self.tra_loi_loi(500, "khong lay duoc video\n")
            return
        nguon_hinh = dong[0]
        nguon_tieng = dong[1] if len(dong) > 1 else dong[0]
        self.ghep_av(nguon_hinh, nguon_tieng, fps)

    def ghep_av(self, nguon_hinh, nguon_tieng, fps):
        noi = []
        if nguon_hinh.startswith("http"):
            noi = ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"]
        loc = ("fps=%d,scale=320:240:force_original_aspect_ratio=decrease,"
               "pad=320:240:(ow-iw)/2:(oh-ih)/2" % fps)        # giu net
        ff_hinh = [FFMPEG, "-loglevel", "error"] + noi + [
            "-i", nguon_hinh, "-an", "-vf", loc,
            "-c:v", "mjpeg", "-q:v", "10", "-pix_fmt", "yuvj420p", "-f", "mjpeg", "pipe:1"]
        ff_tieng = [FFMPEG, "-loglevel", "error"] + noi + [
            "-i", nguon_tieng, "-vn", "-ac", "1", "-ar", str(AM_HZ),
            "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1"]
        p_hinh = subprocess.Popen(ff_hinh, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        p_tieng = subprocess.Popen(ff_tieng, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-yt-av")
            self.end_headers()
            self.wfile.write(struct.pack("<4sBI", b"YAV1", fps, AM_HZ))
            ghep_luong(p_hinh.stdout, p_tieng.stdout, fps, self.wfile.write)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            for tt in (p_hinh, p_tieng):
                tt.kill()
                tt.wait()

    def video(self, vid, fps):
        """Thu nghiem: tra ve video YouTube dang chuoi anh JPEG 320x240 (khong co tieng)."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
            self.tra_loi_loi(400, "ma video sai\n")
            return
        try:
            fps = max(5, min(30, int(fps)))
        except ValueError:
            fps = 15
        print("Video:", vid, fps, "fps")
        lenh = [YTDLP] + JS + ["-f", "bv*[height<=360][vcodec^=avc1]/bv*[height<=360]/bv*/b", "-g", "--no-warnings",
                               "https://www.youtube.com/watch?v=" + vid]
        kq = chay(lenh, 60)
        dong = kq.stdout.strip().splitlines()
        if not dong:
            print(kq.stderr[-500:])
            self.tra_loi_loi(500, "khong lay duoc video\n")
            return
        nguon = dong[0]
        loc = ("fps=%d,scale=320:240:force_original_aspect_ratio=decrease,"
               "pad=320:240:(ow-iw)/2:(oh-ih)/2" % fps)
        ff = [FFMPEG, "-loglevel", "error",
              "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5",
              "-re", "-i", nguon, "-an", "-vf", loc,
              "-c:v", "mjpeg", "-q:v", "9", "-pix_fmt", "yuvj420p", "-f", "mjpeg", "pipe:1"]
        tien_trinh = subprocess.Popen(ff, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "video/x-mjpeg")
            self.end_headers()
            while True:
                khoi = tien_trinh.stdout.read(4096)
                if not khoi:
                    break
                self.wfile.write(khoi)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            tien_trinh.kill()
            tien_trinh.wait()

    def phat(self, vid, ss="0"):
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
            self.tra_loi_loi(400, "ma video sai\n")
            return
        try:
            ss = max(0, min(int(ss), 86400))
        except ValueError:
            ss = 0
        print("Phat:", vid, "tu giay", ss)
        nguon = None
        cu = NGUON_NHO.get(vid)
        if cu and time.time() - cu[1] < 1800:       # tua: dung lai link da lay (nhanh hon)
            nguon = cu[0]
        if not nguon:
            lenh = [YTDLP] + JS + ["-f", "bestaudio/best", "-g", "--no-warnings",
                                   "https://www.youtube.com/watch?v=" + vid]
            kq = chay(lenh, 60)
            dong = kq.stdout.strip().splitlines()
            if not dong:
                print(kq.stderr[-500:])
                self.tra_loi_loi(500, "khong lay duoc nhac\n")
                return
            nguon = dong[0]
            NGUON_NHO[vid] = (nguon, time.time())
        dau = ["-ss", str(ss)] if ss > 0 else []
        ff = [FFMPEG, "-loglevel", "error",
              "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "5"] + dau + [
              "-i", nguon, "-vn", "-map_metadata", "-1",
              "-codec:a", "libmp3lame", "-b:a", TOC_DO_MP3, "-ar", "44100", "-ac", "2",
              "-write_xing", "0", "-id3v2_version", "0", "-f", "mp3", "pipe:1"]
        tien_trinh = subprocess.Popen(ff, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "audio/mpeg")
            self.end_headers()
            while True:
                khoi = tien_trinh.stdout.read(4096)
                if not khoi:
                    break
                self.wfile.write(khoi)
        except (BrokenPipeError, ConnectionResetError):
            pass            # ESP32 da thoat / chuyen bai
        finally:
            tien_trinh.kill()
            tien_trinh.wait()


def tra_loi_udp():
    """Tra loi goi 'YTHERE' de ESP32 tu tim ra may chu."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("", PORT))
    while True:
        data, dia_chi = s.recvfrom(64)
        if data.startswith(b"YTHERE"):
            s.sendto(b"YTSRV", dia_chi)


def dia_chi_may():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "(khong ro)"


def main():
    for ten in (YTDLP, FFMPEG):
        if not shutil.which(ten) and not os.path.exists(ten):
            print("THIEU chuong trinh:", ten, "- xem huong dan cai dat")
            sys.exit(1)
    threading.Thread(target=tra_loi_udp, daemon=True).start()
    may_chu = ThreadingHTTPServer(("", PORT), Xuly)
    print("May chu nhac YouTube v10 dang chay. Dia chi may: %s  cong %d" % (dia_chi_may(), PORT))
    print("MA MAY CHU (nhap vao Web cai dat cua mach):", MA)
    print("ESP32 se tu tim thay. Nhan Ctrl+C de tat.")
    try:
        may_chu.serve_forever()
    except KeyboardInterrupt:
        print("\nDa tat.")


if __name__ == "__main__":
    main()
