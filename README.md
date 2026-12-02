# 웨이퍼 U자 노치 폭 측정

확대 이미지에서 노치 입구 기준선과 가장 깊은 점 사이를 전체 깊이로 잡습니다. 기준선과 평행한 측정선이 양쪽 노치 벽과 만나는 거리를 지정한 깊이마다 계산하고, 폭과 교점을 PNG에 표시합니다. 좌우 어느 방향을 바라보는 홈이든 처리합니다. 입력에는 세로에 가까운 가장자리, 노치 하나, 위아래 직선 가장자리 일부가 모두 보여야 합니다.

기본 `exterior` 모드는 이미지 좌우 테두리의 거의 흰 배경에서 출발해, 배경 쪽에서 처음으로 어두운 띠가 이어지는 윤곽을 찾습니다. 배경에서 단절된 띠 내부의 흰 반사는 측정 경계 후보에서 제외합니다. 배경과 양쪽 어깨를 충분히 확인할 수 없으면 CSV에 오류를 기록합니다.

기본 PNG에는 **0%, 20%, 40%, 60%, 80%**의 다섯 측정선을 표시합니다. `0%`는 위·아래 벽이 각각 기존 직선에서 굽기 시작하는 위치를 추정해 기준선 위에 표시합니다. 어깨의 시작 위치를 안정적으로 맞추기 어려우면 기준선 바로 안쪽의 교점을 찾아 기준선에 투영합니다. `20~80%`는 전체 깊이에 대한 비율로 계산합니다. 둥근 홈의 `100%`는 단일 최심점이며 CSV와 함수 반환값에는 폭을 `0`으로 기록합니다.

## 파일에서 설정하고 실행

`notch_measure.py` 맨 아래 `if __name__ == "__main__":` 블록에서 `INPUT_DIR`와 `OUTPUT_DIR`를 실제 폴더로 바꿉니다. 같은 블록의 `OPTIONS`에서는 밝기 기준, 측정 깊이, ROI를 조절합니다. `EDGE`, `RECURSIVE`, `PREVIEW`로 배치 실행 방식을 정합니다. 초기 경로는 스크립트 옆의 `images`와 `results` 폴더입니다.

```python
        INPUT_DIR = "D:/wafer/images"
        OUTPUT_DIR = "D:/wafer/results"
        EDGE = "exterior"
        OPTIONS = MeasurementOptions(
            depth_percentages=(0, 20, 40, 60, 80, 100),
            background_white_min=245,
            outline_dark_max=170,
        )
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
| `OPTIONS`의 `background_white_min` | `245` | `exterior`가 흰 배경 후보로 포함할 최소 밝기. 8비트 밝기 기준 |
| `OPTIONS`의 `outline_dark_max` | `170` | `exterior`가 검은 윤곽으로 판단할 최대 밝기. 8비트 밝기 기준이며 배경 최소 밝기보다 낮게 지정 |
| `EDGE` | `"exterior"` | 거의 흰 배경과 그 배경이 만나는 검은 윤곽으로 측정. 이전 방식과 비교할 때 `"inner"`, `"white_background"`, `"strongest"` 선택 가능 |
| `RECURSIVE`, `EXTENSIONS` | `True`, `.png`, `.jpg`, `.jpeg`, `.bmp`, `.tif`, `.tiff` | 하위 폴더 검색 여부와 처리할 이미지 확장자 |
| `UM_PER_PIXEL` | `None` | 입력 이미지의 1 px에 해당하는 실제 길이(`um`). 오버레이를 `um`로 표시하고 CSV에 `*_um` 열을 추가. 가로·세로 픽셀 간격이 같아야 함 |
| `PREVIEW` | `"widths"` | 설정한 깊이 중 0% 이상 100% 미만의 폭을 PNG에 표시. `"full"`은 전체 깊이와 지정한 입구·최심점을 JPEG로 표시. `"none"`은 CSV만 저장 |
| `PREVIEW_MAX_SIDE` | `1200` | 오버레이 이미지의 최대 변 길이. CSV 수치는 언제나 입력 이미지 해상도 기준 |
| `CSV_PATH`, `OVERLAYS_DIR` | `None` | 필요하면 CSV 파일과 오버레이 폴더의 경로를 각각 지정 |

각 환경의 실물 치수 정확도는 보정된 기준 시편으로 확인할 수 있습니다.

이전 방식의 `inner`는 열린 쪽 윤곽을 우선하며 일반 추적에 실패하면 흰 홈과 검은 경계의 명암 단서로 재시도합니다. `white_background`는 이 명암 단서가 있는 경계를 추적하고, `strongest`는 가장 일관된 명암 경계를 추적합니다. 세 모드는 비교용으로 기존 0% 계산을 사용합니다.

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

영상에서 이미 배경과 윤곽을 이진화했다면, 복사한 함수 정의 아래에서 `measure_notch_binary()`를 호출합니다. 이 함수는 `bool`, `0/1`, `0/255` 중 하나의 형식으로 된 2차원 마스크를 받습니다. 기본 `background="white"`에서는 `True`, `1`, `255`가 배경입니다. 배경이 `False` 또는 `0`인 마스크는 `background="black"`을 지정합니다.

```python
# binary_mask는 배경이 255이고 윤곽이 0인 2차원 마스크
settings = MeasurementOptions(depth_percentages=(0, 20, 40, 60, 80))
result = measure_notch_binary(binary_mask, background="white", options=settings)
print(result.widths_px[0], result.widths_px[20])
```

이진 함수에서도 `MeasurementOptions`로 측정 깊이와 ROI를 지정할 수 있습니다. 반환 형식과 좌표, 보정 방식은 `measure_notch()`와 같습니다.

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
    edge="exterior",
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

명령줄에 인수를 주면 폴더, 단일 이미지 또는 ZIP을 바로 처리할 수 있습니다. 보정값은 `--um-per-pixel`로 지정하거나 JSON의 `um_per_pixel`에 저장합니다. `background_white_min`, `outline_dark_max`, `edge`도 `notch_config.json`에서 설정할 수 있습니다. `--config`를 쓰는 경우 상대 경로는 설정 파일이 있는 폴더를 기준으로 해석합니다. 입력 경로, `--output-dir`, `--um-per-pixel`을 명령줄에도 지정하면 명령줄 값이 우선합니다.

```powershell
python .\notch_measure.py 'D:/wafer/images' --output-dir 'D:/wafer/results' --um-per-pixel 0.5
python .\notch_measure.py --config .\notch_config.json
python .\notch_measure.py 'D:/wafer/lot_B' --output-dir 'D:/wafer/lot_B_results' --config .\notch_config.json
python .\notch_measure.py --help
```

## 합성 테스트셋과 평가

현재 `exterior` 기본 모드와 `measure_notch_binary()`를 004와 비슷하게 생성한 이미지, 흰 반사 편집본, 정답 좌표가 있는 합성 시험으로 검증했습니다. [평가 수치와 단계별 시각화](docs/exterior/README.md)

이전 추적 모드의 평가에서는 흰 배경, 검은 노치 윤곽, 혼합 재질과 반사를 포함한 합성 160장으로 당시 버전을 비교했습니다. [평가 결과와 재현 방법](docs/BENCHMARK_KO.md)

`exterior` 추가 전 두 모드로 검은 띠 내부의 흰 반사를 확대한 10쌍을 비교했습니다. [이전 시험과 로직 시각화](docs/white-ribbon/README.md)
