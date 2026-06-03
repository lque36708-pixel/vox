# VOX — YouTube Music Player

Trình phát nhạc YouTube dòng lệnh (CLI), viết bằng Python.

## Cài đặt

### Cách 1 — Git clone + pip

```bash
git clone https://github.com/lque36708-pixel/vox.git
cd vox
pip install -r requirements.txt
sudo apt install mpv          # Debian/Ubuntu
python vox_cli.py
```

### Cách 2 — .deb package (Debian/Ubuntu)

Tải file `.deb` từ [Releases](https://github.com/lque36708-pixel/vox/releases), sau đó:

```bash
sudo dpkg -i vox_1.0.0_all.deb
vox
```

## Yêu cầu

- Python 3.9+
- [mpv](https://mpv.io/) (player engine)
- Pip packages: xem `requirements.txt`

## Sử dụng

Gõ `?` để xem danh sách lệnh. Các lệnh cơ bản:

| Lệnh | Chức năng |
|------|-----------|
| `search <keyword>` | Tìm kiếm YouTube |
| `play <number>/<name>` | Phát nhạc |
| `pause` / `resume` | Tạm dừng / tiếp tục |
| `next` / `prev` | Bài tiếp / trước |
| `dl <name>` | Tải nhạc về máy |
| `feed` | Xem gợi ý |
| `queue` | Xem hàng chờ |
| `pls` | Danh sách playlist |
