# 흰 반사 띠 추가 시험과 측정 로직

2026-12-02 재시험입니다. 실사 004를 참고해 생성한 정상형 5장과 변형형 5장에 흰 반사를 넓힌 대응 이미지 10장을 사용했습니다. 20장 모두 1145×1374 px입니다. 원본과 편집본의 같은 ID를 짝지어 `inner`와 `white_background`에서 각각 측정했습니다. [정상형 전후 이미지](normal-pairs.jpg) · [변형형 전후 이미지](defect-pairs.jpg)

## 재시험 결과

| 이미지 | `inner` 측정 반환 | `white_background` 측정 반환 |
| --- | ---: | ---: |
| 편집 전 정상형 | 5/5 | 5/5 |
| 편집 전 변형형 | 5/5 | 5/5 |
| 편집 후 정상형 | 5/5 | 5/5 |
| 편집 후 변형형 | 5/5 | 5/5 |

측정 반환은 0·20·40·60·80% 폭이 계산됐다는 뜻입니다. 0%의 독립 정답 좌표는 이 시험에 없으며, 변형형의 측정값 반환으로 불량 판별 성능을 판단할 수 없습니다. 검은 띠 내부에서 배경과 연결되지 않은 흰 영역의 비율을 추정한 결과, 이미지별 중앙값은 **7.17%에서 26.27%**로 증가했습니다. 이 밝기 지표는 편집 확인용이며 아래 추적기의 가중치와는 독립입니다.

| 같은 이미지에서 두 모드의 0% 폭 차이 | 편집 전 | 편집 후 |
| --- | ---: | ---: |
| 10장 중앙값 | 0.64 px | 0.07 px |
| 10장 최대값 | 136.76 px · D05 | 77.45 px · N12 |

이미지별로 반응이 달랐습니다. N12의 0% 모드 차이는 편집 전 **2.51 px**, 편집 후 **77.45 px**입니다. 편집본 한 장에서 `inner`는 **997.33 px**, `white_background`는 **1,074.77 px**를 반환했습니다. D05의 `inner`는 편집 전 921.98 px, 편집 후 1,048.01 px였습니다. 편집 과정의 윤곽 재구성도 원본과 편집본의 차이에 영향을 줄 수 있습니다. [이미지별 폭·0% 교점 CSV](paired-measurements.csv) · [정량 요약과 입력 해시](test-summary.json)

![N12의 원본, 흰 반사 확대 편집본, 두 모드의 폭](n12-mode-comparison.jpg)

## 경계가 선택되는 과정

```mermaid
flowchart TD
    A["ROI · 회색조 · 축소 · 가로 방향 Sobel"] --> B{"추적 모드"}
    B -->|inner| C["부호별 기울기로 경로 추적 · U 형상과 양 끝 검사"]
    C --> D{"일반 경로와 측정이 유효한가"}
    D -->|유효| G["원본 해상도 윤곽 · 기준선 · 수직 깊이"]
    D -->|실패 시 재시도| E["흰 홈과 인접한 검은 선에 가중치"]
    B -->|white_background| E
    E --> F["가중 경로 추적 · 원본 해상도 보정 · 짧은 약한 구간 보간"]
    F -->|유효| G
    F -->|실패| H["미측정"]
    G --> I["20~80% 실제 깊이에서 두 교점의 간격 계산"]
    G --> J["0%용 안쪽 교점 두 개를 기준선에 투영"]
```

편집본 N12의 코드 실행에서 중간 배열을 캡처했습니다. 2번 패널은 밝은 홈과 인접한 검은 영역의 단서이고, 3번은 이 단서와 부호가 맞는 가로 기울기를 합친 추적 점수와 선택 경로입니다. 4번의 주황색은 `inner`, 청록색은 `white_background`입니다. N12의 `inner`는 일반 경로에서 기울기 부호 −1, `white_background`는 밝은 홈 경로에서 +1을 선택했습니다. 원본 해상도에서 두 윤곽의 행별 가로 거리 중앙값은 **48.53 px**였습니다. [캡처 수치](n12-trace-values.json)

![N12의 입력, 밝은 배경 단서, 초기 경로, 원본 해상도 윤곽 비교](n12-trace-stages.png)

## 0% 입구 계산

20~80%는 각 깊이에서 두 벽과 만나는 점을 사용합니다. 0%는 약간 안쪽에서 양쪽 벽과 만나는 점을 찾고, 두 점을 깊이 0의 기준선에 수직 투영해 입구 폭을 추정합니다. 이때 안쪽 깊이는 `max(0.8 px, 전체 깊이 × 0.01, 기준선 오차 보정값 × 2.5)`입니다. 따라서 둥근 코너가 직선에서 처음 굽어지는 위치보다 안쪽에 코너가 잡힐 수 있습니다.

아래 N12의 `white_background` 그래프는 위·아래 코너를 확대한 것입니다. 파란색은 추적 윤곽의 수직 깊이, 주황색은 **4.07 px** 안쪽의 교점, 검은 점은 그 교점을 기준선에 투영한 0% 끝점입니다.

![N12의 위아래 어깨에서 0% 기준선으로 투영하는 과정](n12-zero-projection.png)

## 재현

검출기는 커밋 [`9b2790e`](https://github.com/NS-DDC/wafer-notch-measurement/commit/9b2790e785e5ad3defd4381ae1fa45d7dbd5935e)의 동작을 사용했습니다. Windows Python 3.8.10과 3.9.13에서 각각 40회 측정했으며, 편집 전후의 CSV가 두 환경에서 바이트 단위로 일치했습니다. NumPy는 1.24.4, OpenCV는 4.11.0입니다.

로컬 데이터의 편집 전 대응 10장과 편집본 10장을 두 폴더에 둔 뒤 저장소 루트에서 실행합니다. 같은 ID와 두 입력 파일의 SHA-256은 요약 JSON에서 확인할 수 있습니다.

```powershell
python .\notch_measure.py 'D:/tests/before' --output-dir 'D:/results/before-inner' --edge inner
python .\notch_measure.py 'D:/tests/before' --output-dir 'D:/results/before-white' --edge white_background
python .\notch_measure.py 'D:/tests/after' --output-dir 'D:/results/after-inner' --edge inner
python .\notch_measure.py 'D:/tests/after' --output-dir 'D:/results/after-white' --edge white_background
python .\tools\visualize_notch_logic.py 'D:/tests/after/normal/N12.png' 'D:/results/n12-diagrams'
```
