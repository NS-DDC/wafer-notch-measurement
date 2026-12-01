# 웨이퍼 U자 노치 폭 측정

확대 이미지에서 노치 입구 기준선과 가장 깊은 점 사이를 전체 깊이로 잡습니다. 기준선과 평행한 측정선이 양쪽 노치 벽과 만나는 거리를 지정한 깊이마다 계산하고, 폭과 교점을 PNG에 표시합니다. 좌우 어느 방향을 바라보는 홈이든 처리합니다. 입력에는 세로에 가까운 가장자리, 노치 하나, 위아래 직선 가장자리 일부가 모두 보여야 합니다.

## 실행

Windows PowerShell에서 Python 3.8 또는 3.9 환경을 사용합니다.

```powershell
python -m pip install -r .\requirements.txt
python .\notch_measure.py 'D:/wafer/images' --output-dir 'D:/wafer/results'
```

실행하면 `D:/wafer/results/notch_measurements.csv`와 `D:/wafer/results/overlays/`가 생성됩니다. 기본 설정으로 입력 하위 폴더까지 확인하고, 원래의 하위 폴더 구조를 오버레이에도 유지합니다. 예를 들어 `lot_A/001.jpg`의 오버레이는 `overlays/lot_A/001.jpg.png`입니다. 이미지 측정에 실패하면 CSV에 파일명과 `error`를 기록한 뒤 다음 이미지를 처리합니다. CSV의 `overlay` 열에는 이번 실행에서 성공적으로 저장한 오버레이의 경로가 기록됩니다.

## 파라미터 변경

`notch_config.json`에서 `input_dir`와 `output_dir`를 실제 폴더로 수정한 후 실행합니다. 상대 경로는 설정 파일이 있는 폴더를 기준으로 해석합니다. Windows에서도 예시처럼 경로에 `/`를 쓰면 JSON의 역슬래시 이스케이프가 필요 없습니다. 결과를 입력 아래의 하위 폴더에 저장하면 그 하위 폴더는 검색에서 건너뜁니다.

```powershell
python .\notch_measure.py --config .\notch_config.json
```

| 설정 | 기본값 | 변경 효과 |
| --- | --- | --- |
| `input_dir`, `output_dir` | `./images`, `./results` | 검사 이미지 폴더와 CSV·오버레이 저장 폴더 |
| `recursive` | `true` | `false`로 바꾸면 입력 폴더의 바로 아래 이미지만 처리 |
| `extensions` | `.png`, `.jpg`, `.jpeg`, `.bmp`, `.tif`, `.tiff` | 처리할 이미지 확장자 지정 |
| `depth_percentages` | `[0, 20, 40, 60, 80, 100]` | 측정 깊이 지정. 예를 들어 `[10, 25, 50, 75, 90]` |
| `roi` | `null` | 전체 이미지 사용. `[x, y, 폭, 높이]`를 지정하면 모든 이미지에서 해당 영역만 탐색. 오버레이 좌표는 전체 이미지에 맞춰 표시 |
| `edge` | `inner` | 반사 띠의 양쪽에서 같은 모양의 홈이 잡히면 열린 쪽 경계 사용. `strongest`는 가장 일관되게 탐색되는 경계 사용 |
| `um_per_pixel` | `null` | 입력 해상도에 맞는 `µm/px`를 지정하면 CSV에 `µm` 열 추가. 가로·세로 픽셀 간격이 같아야 함 |
| `preview` | `widths` | 지정한 내부 깊이(0% 초과 100% 미만)의 측정선을 PNG로 저장. `full`은 전체 깊이와 지정한 입구·최심점을 JPEG로 표시. `none`은 CSV만 저장 |
| `preview_max_side` | `1200` | 오버레이 이미지의 최대 변 길이. CSV 수치는 언제나 입력 이미지 해상도 기준 |
| `search_x_fraction` | `[0.05, 0.95]` | 이미지 또는 ROI 안에서 가장자리를 찾는 가로 범위. 예를 들어 `[0.20, 0.80]`은 좌우 20% 잡영을 제외 |
| `rim_fraction` | `0.10` | 입구 기준선을 맞출 때 위아래에서 각각 사용하는 행 비율. 설정 가능 범위는 `0.04`~`0.20` |
| `min_depth_fraction` | `0.035` | 최소 검출 깊이의 가로 폭 대비 비율. 얕은 홈을 찾으려면 낮추고 작은 잡영을 건너뛰려면 높임. 설정 가능 범위는 `0.005`~`0.4` |

설정 파일을 유지한 채 다른 배치를 돌릴 수 있습니다. 명령줄의 입력 경로와 `--output-dir`가 설정 파일의 경로보다 우선합니다.

```powershell
python .\notch_measure.py 'D:/wafer/lot_B' --output-dir 'D:/wafer/lot_B_results' --config .\notch_config.json
```

`0%`는 기준선에 투영한 입구 폭 추정값입니다. 둥근 홈의 `100%`는 단일 최심점으로 정의해 폭을 `0`으로 기록합니다. 각 환경의 실물 치수 정확도는 보정된 기준 시편으로 확인할 수 있습니다.

## Python에서 직접 호출

입력·저장 경로와 파라미터를 Python 변수로 관리하려면 `process_folder()`를 사용합니다. JSON 파일 없이 호출할 수 있습니다.

```python
from notch_measure import MeasurementOptions, process_folder

settings = MeasurementOptions(
    depth_percentages=(20, 40, 60, 80),
    roi=None,  # 필요하면 (x, y, 폭, 높이)를 지정
)
batch = process_folder(
    "D:/wafer/images",
    "D:/wafer/results",
    options=settings,
    edge="inner",
    recursive=True,
    preview="widths",  # "full"은 깊이축 포함, "none"은 CSV만 저장
    um_per_pixel=None,
)

print(batch.succeeded, batch.failed, batch.csv_path)
for entry in batch.images:
    if entry.ok:
        print(entry.image, entry.measurement.widths_px, entry.overlay_path)
    else:
        print(entry.image, entry.error)
```

`batch.images`에는 파일별 결과가 들어갑니다. `entry.measurement.depth_px`는 전체 깊이, `entry.measurement.widths_px[20]`은 20% 지점 폭, `entry.measurement.sections`는 깊이별 폭과 양쪽 교점입니다. `csv_path=`와 `overlays_dir=`를 넘기면 각각의 저장 경로를 따로 지정할 수 있습니다. 잘못된 폴더나 설정은 예외로 전달되고, 개별 이미지 실패는 `entry.error`와 CSV에 기록됩니다.

이미지 한 장을 파일에서 읽어 측정할 때는 `process_image()`를 사용합니다.

```python
from notch_measure import MeasurementOptions, process_image

result = process_image(
    "D:/wafer/images/001.png",
    options=MeasurementOptions(depth_percentages=(20, 40, 60, 80)),
    overlay_path="D:/wafer/results/001_marked.png",
)
print(result.widths_px[20])
```

OpenCV 배열을 이미 가지고 있다면 `measure_notch()`로 바로 측정하고 `draw_measurement()`로 오버레이 배열을 그릴 수 있습니다.

```python
from notch_measure import draw_measurement, measure_notch

result = measure_notch(image, options=settings)
marked = draw_measurement(image, result, max_side=1200, widths_only=True)
```

`image`는 OpenCV 회색조·BGR·BGRA `uint8` 또는 `uint16` 배열입니다. 반환 좌표는 `image` 안의 `(x, y)`입니다. 단일 이미지와 ZIP 입력도 지원합니다. 명령줄 옵션은 `python .\notch_measure.py --help`에서 확인할 수 있습니다.
