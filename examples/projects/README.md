# Ví dụ: project để deploy skill vào

[← README](../../README.md)

File của người deploy (luồng ship lên prod). Mỗi file là một **project**: một gateway riêng, một nhóm skill phục
vụ chung. File project **không liệt kê skill**: skill nào vào project nào là do lệnh `deploy` chỉ định.

| File | Project | Gateway | Cổng API | Redis |
|---|---|---|---|---|
| [van-thu.yaml](van-thu.yaml) | `van-thu` | `:8000` | `8101-8199` | `${REDIS_URL}` |
| [thu-nghiem.yaml](thu-nghiem.yaml) | `thu-nghiem` | `:8001` | `8201-8299` | `${REDIS_URL}` (dùng chung) |

Hai project dùng chung một Redis được vì mọi key có tiền tố `skillops:<project>:`; chỉ cần tên project khác
nhau, và nếu chạy cùng một máy thì cổng gateway và dải cổng API khác nhau.

```bash
skillops --project van-thu.yaml gateway                                                  # gateway của project
skillops --config ../phan-loai-van-ban/skillops.yaml --project van-thu.yaml deploy       # deploy skill vào project
skillops --project van-thu.yaml status                                                   # trạng thái project
```

Log của các tiến trình API nằm trong `logs/` cạnh file project (`log_dir`). Chi tiết mọi khóa:
[Project: file config và gateway riêng](../../docs/ship-len-prod.md#2-project-file-config-và-gateway-riêng).
