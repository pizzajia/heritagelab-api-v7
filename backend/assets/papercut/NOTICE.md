# U²-Net local segmentation model

- Original project: [U²-Net](https://github.com/xuebinqin/U-2-Net), Xuebin Qin et al., Pattern Recognition 2020.
- Model: U2NETP, lightweight salient object detection.
- ONNX release source: [rembg model release](https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx).
- Expected MD5 from the [rembg U2NETP adapter](https://github.com/danielgatis/rembg/blob/main/rembg/sessions/u2netp.py): `8e83ca70e441ab06c318d82300c84806`.
- Verified SHA256: `309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8`.
- Original project's license: Apache-2.0 (see LICENSE-U2NET.txt). The author's [model-weight license clarification](https://github.com/xuebinqin/U-2-Net/issues/208) distinguishes the model weights from training dataset rights. This project uses the downloaded weight for local educational inference.

The model is used for foreground identification. Its output is further processed by the project's paper-cut geometry, validation and rendering logic.
