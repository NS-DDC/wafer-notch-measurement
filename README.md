# 웨이퍼 U자 노치 폭 측정

확대 이미지에서 노치 입구 기준선과 가장 깊은 점 사이를 전체 깊이로 잡습니다. 기준선과 평행한 측정선이 양쪽 노치 벽과 만나는 거리를 지정한 깊이마다 계산하고, 폭과 교점을 PNG에 표시합니다. 좌우 어느 방향을 바라보는 홈이든 처리합니다. 입력에는 세로에 가까운 가장자리, 노치 하나, 위아래 직선 가장자리 일부가 모두 보여야 합니다.

기본 PNG에는 **0%, 20%, 40%, 60%, 80%**의 다섯 측정선을 표시합니다. `0%`는 기준선에 투영한 입구 폭의 추정값입니다. 둥근 홈의 `100%`는 단일 최심점이며 CSV와 함수 반환값에는 폭을 `0`으로 기록합니다.

## 파일에서 설정하고 실행

`notch_measure.py` 맨 아래 `if __name__ == "__main__":` 블록에서 `INPUT_DIR`와 `OUTPUT_DIR`를 실제 폴더로 바꿉니다. 같은 블록의 `OPTIONS`에서 측정 깊이와 ROI를 조절하고 `EDGE`, `RECURSIVE`, `PREVIEW`로 배치 실행 방식을 정합니다. 초기 경로는 스크립트 옆의 `images`와 `results` 폴더입니다.

```python
        INPUT_DIR = "D:/wafer/images"
        OUTPUT_DIR = "D:/wafer/results"
```

Python 3.8 또는 3.9 환경의 PowerShell에서 실행합니다.

```powershell
python -m pip install numpy==1.24.4 opencv-python-headless==4.11.0.86
python .\notch_measure.py
```

`UM_PER_PIXEL = None`인 상태에서 터미널로 인수 없이 실행하면 픽셀 하나의 실제 길이(`um/px`)를 입력할 수 있습니다. 예를 들어 `0.5`를 입력하면 폭 `100 px`를 `50 um`로 표시합니다. 빈 값으로 Enter를 누르면 `px`로 표시합니다. 값을 고정하려면 맨 아래 설정을 `UM_PER_PIXEL = 0.5`로 바꾸면 됩니다. 보정값을 지정하면 오버레이에는 `um`, CSV에는 `px`와 `um` 값이 함께 기록됩니다.

실행하면 `D:/wafer/results/notch_measurements.csv`와 `D:/wafer/results/overlays/`가 생성됩니다. 기본 설정으로 입력 하위 폴더까지 확인하고, 원래의 하위 폴더 구조를 오버레이에도 유지합니다. 예를 들어 `lot_A/001.jpg`의 오버레이는 `overlays/lot_A/001.jpg.png`입니다. 이미지 측정에 실패하면 CSV에 파일명과 `error`를 기록한 뒤 다음 이미지를 처리합니다. CSV의 `overlay` 열에는 이번 실행에서 성공적으로 저장한 오버레이의 경로가 기록됩니다.

결과를 입력 아래의 하위 폴더에 저장하면 그 하위 폴더는 검색에서 건너뜁니다.

| 설정 | 기본값 | 변경 효과 |
| --- | --- | --- |
| `INPUT_DIR`, `OUTPUT_DIR` | 스크립트 옆 `images`, `results` | 검사 이미지 폴더와 CSV·오버레이 저장 폴더 |
| `OPTIONS`의 `depth_percentages` | `(0, 20, 40, 60, 80, 100)` | 측정 깊이 지정. 예를 들어 `(10, 25, 50, 75, 90)` |
| `OPTIONS`의 `roi` | `None` | 전체 이미지 사용. `(x, y, 폭, 높이)`를 지정하면 모든 이미지에서 해당 영역만 탐색. 오버레이 좌표는 전체 이미지에 맞춰 표시 |
| `OPTIONS`의 `search_x_fraction` | `(0.05, 0.95)` | 이미지 또는 ROI 안에서 가장자리를 찾는 가로 범위. 예를 들어 `(0.20, 0.80)`은 좌우 20% 잡영을 제외 |
| `OPTIONS`의 `rim_fraction` | `0.10` | 입구 기준선을 맞출 때 위아래에서 각각 사용하는 행 비율. 설정 가능 범위는 `0.04`~`0.20` |
| `OPTIONS`의 `min_depth_fraction` | `0.035` | 최소 검출 깊이의 가로 폭 대비 비율. 얕은 홈을 찾으려면 낮추고 작은 잡영을 건너뛰려면 높임. 설정 가능 범위는 `0.005`~`0.4` |
| `EDGE` | `"inner"` | 열린 쪽 윤곽을 우선하고 일반 추적에 실패하면 흰 홈과 검은 경계를 단서로 재시도. `"white_background"`는 처음부터 흰 홈과 검은 경계를 사용. `"strongest"`는 영상에서 가장 일관된 명암 경계를 사용 |
| `RECURSIVE`, `EXTENSIONS` | `True`, `.png`, `.jpg`, `.jpeg`, `.bmp`, `.tif`, `.tiff` | 하위 폴더 검색 여부와 처리할 이미지 확장자 |
| `UM_PER_PIXEL` | `None` | 입력 이미지의 1 px에 해당하는 실제 길이(`um`). 오버레이를 `um`로 표시하고 CSV에 `*_um` 열을 추가. 가로·세로 픽셀 간격이 같아야 함 |
| `PREVIEW` | `"widths"` | 설정한 깊이 중 0% 이상 100% 미만의 폭을 PNG에 표시. `"full"`은 전체 깊이와 지정한 입구·최심점을 JPEG로 표시. `"none"`은 CSV만 저장 |
| `PREVIEW_MAX_SIDE` | `1200` | 오버레이 이미지의 최대 변 길이. CSV 수치는 언제나 입력 이미지 해상도 기준 |
| `CSV_PATH`, `OVERLAYS_DIR` | `None` | 필요하면 CSV 파일과 오버레이 폴더의 경로를 각각 지정 |

각 환경의 실물 치수 정확도는 보정된 기준 시편으로 확인할 수 있습니다.

## Python에서 직접 호출

`notch_measure.py`의 첫 줄부터 `# ===== 복사 범위 끝 =====` 표시 바로 위까지 복사해 사용 중인 `.py` 파일의 최상위에 붙여 넣습니다. 기존 파일에 `from __future__` 문이 있다면 그 아래에 두고, 측정 함수를 호출하는 코드보다 앞에 배치합니다. 실행 환경에는 NumPy와 OpenCV가 필요합니다. 측정과 저장은 붙여 넣은 함수를 호출할 때 실행되며, 이미지와 옵션은 함수 인수로 전달합니다.

이미지 처리 파이프라인에서 OpenCV 배열을 받아서 측정하고 오버레이를 만듭니다.

```python
scale = 0.5  # 1 px당 실제 길이(um)
settings = MeasurementOptions(depth_percentages=(0, 20, 40, 60, 80))
result = measure_notch(image, options=settings)
width_20_um = result.widths_um(scale)[20]
marked = draw_measurement(image, result, max_side=1200, widths_only=True, um_per_pixel=scale)
```

`image`에는 OpenCV 회색조·BGR·BGRA `uint8` 또는 `uint16` 배열을 전달합니다. 반환 좌표는 `image` 안의 `(x, y)`입니다. `marked`는 오버레이 배열이므로 호출한 프로그램에서 다음 단계나 저장에 사용할 수 있습니다.

다른 프로그램에서 폴더 전체를 처리할 때는 `process_folder()`를 사용합니다.

```python
scale = 0.5
settings = MeasurementOptions(
    depth_percentages=(0, 20, 40, 60, 80),
    roi=None,  # 필요하면 (x, y, 폭, 높이)를 지정
)
batch = process_folder(
    "D:/wafer/images",
    "D:/wafer/results",
    options=settings,
    edge="inner",
    recursive=True,
    preview="widths",  # "full"은 깊이축 포함, "none"은 CSV만 저장
    um_per_pixel=scale,
)

print(batch.succeeded, batch.failed, batch.csv_path)
for entry in batch.images:
    if entry.ok:
        print(entry.image, entry.measurement.widths_um(scale), entry.overlay_path)
    else:
        print(entry.image, entry.error)
```

`batch.images`에는 파일별 결과가 들어갑니다. `entry.measurement.depth_px`는 전체 깊이, `entry.measurement.widths_px[20]`은 20% 지점 폭, `entry.measurement.sections`는 깊이별 폭과 양쪽 교점입니다. `csv_path=`와 `overlays_dir=`를 넘기면 각각의 저장 경로를 따로 지정할 수 있습니다. 잘못된 폴더나 설정은 예외로 전달되고, 개별 이미지 실패는 `entry.error`와 CSV에 기록됩니다.

이미지 한 장을 파일에서 읽어 측정할 때는 `process_image()`를 사용합니다.

```python
scale = 0.5
result = process_image(
    "D:/wafer/images/001.png",
    options=MeasurementOptions(depth_percentages=(0, 20, 40, 60, 80)),
    overlay_path="D:/wafer/results/001_marked.png",
    um_per_pixel=scale,
)
print(result.widths_um(scale)[20])
```

## 명령줄과 JSON 설정

명령줄에 인수를 주면 폴더, 단일 이미지 또는 ZIP을 바로 처리할 수 있습니다. 보정값은 `--um-per-pixel`로 지정하거나 JSON의 `um_per_pixel`에 저장합니다. `--config`를 쓰는 경우 `notch_config.json`의 상대 경로는 설정 파일이 있는 폴더를 기준으로 해석합니다. 입력 경로, `--output-dir`, `--um-per-pixel`을 명령줄에도 지정하면 명령줄 값이 우선합니다.

```powershell
python .\notch_measure.py 'D:/wafer/images' --output-dir 'D:/wafer/results' --um-per-pixel 0.5
python .\notch_measure.py --config .\notch_config.json
python .\notch_measure.py 'D:/wafer/lot_B' --output-dir 'D:/wafer/lot_B_results' --config .\notch_config.json
python .\notch_measure.py --help
```

## 합성 테스트셋과 평가

흰 배경, 검은 노치 윤곽, 혼합 재질과 반사를 포함한 합성 160장으로 기존 버전과 비교했습니다. [평가 결과와 재현 방법](docs/BENCHMARK_KO.md)

검은 띠 내부의 흰 반사를 확대한 10쌍을 두 모드로 다시 측정하고, N12의 경계 선택과 0% 계산을 시각화했습니다. [추가 시험과 로직 시각화](docs/white-ribbon/README.md)
