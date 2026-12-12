#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["onnx>=1.14.0", "numpy>=1.24.0", "onnxruntime>=1.16.0"]
# ///
"""從抽出的權重建立 ONNX 模型（不需要 TensorFlow）"""

from pathlib import Path
import numpy as np


def main():
    import onnx
    from onnx import helper, TensorProto, numpy_helper

    root = Path(__file__).resolve().parent
    # 載入權重
    data = np.load(root / "thsr_weights.npz")


    def W(name):
        return data[name].astype(np.float32)


    # ========== 建立 ONNX 圖 ==========
    nodes = []
    initializers = []
    idx = [0]


    def add_init(name, arr):
        initializers.append(numpy_helper.from_array(arr, name))


    def unique(prefix):
        idx[0] += 1
        return f"{prefix}_{idx[0]}"


    # --- Input: (1, 160, 50, 1) NHWC -> 轉成 NCHW for ONNX ---
    input_tensor = helper.make_tensor_value_info("image", TensorProto.FLOAT, [1, 160, 50, 1])

    # Transpose NHWC -> NCHW
    nodes.append(helper.make_node("Transpose", ["image"], ["image_nchw"], perm=[0, 3, 1, 2]))

    # --- Conv1: (3,3,1,32) -> ONNX expects (out, in, kH, kW) ---
    conv1_w = W("Conv1_0").transpose(3, 2, 0, 1)  # (32, 1, 3, 3)
    conv1_b = W("Conv1_1")
    add_init("conv1_w", conv1_w)
    add_init("conv1_b", conv1_b)
    nodes.append(helper.make_node("Conv", ["image_nchw", "conv1_w", "conv1_b"], ["conv1_out"], kernel_shape=[3, 3], pads=[1, 1, 1, 1]))
    nodes.append(helper.make_node("Relu", ["conv1_out"], ["conv1_relu"]))

    # --- MaxPool1: (2,2) ---
    nodes.append(helper.make_node("MaxPool", ["conv1_relu"], ["pool1_out"], kernel_shape=[2, 2], strides=[2, 2]))

    # --- Conv2: (3,3,32,64) ---
    conv2_w = W("Conv2_0").transpose(3, 2, 0, 1)  # (64, 32, 3, 3)
    conv2_b = W("Conv2_1")
    add_init("conv2_w", conv2_w)
    add_init("conv2_b", conv2_b)
    nodes.append(helper.make_node("Conv", ["pool1_out", "conv2_w", "conv2_b"], ["conv2_out"], kernel_shape=[3, 3], pads=[1, 1, 1, 1]))
    nodes.append(helper.make_node("Relu", ["conv2_out"], ["conv2_relu"]))

    # --- MaxPool2: (2,2) ---
    nodes.append(helper.make_node("MaxPool", ["conv2_relu"], ["pool2_out"], kernel_shape=[2, 2], strides=[2, 2]))
    # pool2_out shape: (1, 64, 40, 12) in NCHW

    # --- Reshape to (1, 40, 768) ---
    # 原始 TF: pool2 output (1, 40, 12, 64) NHWC -> reshape (1, 40, 768)
    # ONNX: pool2 output (1, 64, 40, 12) NCHW -> transpose to NHWC first
    nodes.append(helper.make_node("Transpose", ["pool2_out"], ["pool2_nhwc"], perm=[0, 2, 3, 1]))  # (1, 40, 12, 64)
    add_init("reshape_shape", np.array([1, 40, 768], dtype=np.int64))
    nodes.append(helper.make_node("Reshape", ["pool2_nhwc", "reshape_shape"], ["reshaped"]))

    # --- Dense1: (768, 64) + relu ---
    dense1_w = W("dense1_0")  # (768, 64)
    dense1_b = W("dense1_1")  # (64,)
    add_init("dense1_w", dense1_w)
    add_init("dense1_b", dense1_b)
    nodes.append(helper.make_node("MatMul", ["reshaped", "dense1_w"], ["dense1_mm"]))
    nodes.append(helper.make_node("Add", ["dense1_mm", "dense1_b"], ["dense1_add"]))
    nodes.append(helper.make_node("Relu", ["dense1_add"], ["dense1_out"]))
    # dense1_out: (1, 40, 64)

    # --- Bidirectional LSTM 2 (units=128) ---
    # Keras bidirectional LSTM weights:
    # forward: kernel (64, 512), recurrent_kernel (128, 512), bias (512,)
    # backward: kernel (64, 512), recurrent_kernel (128, 512), bias (512,)
    # ONNX LSTM expects: W (num_directions, 4*hidden, input), R (num_directions, 4*hidden, hidden), B (num_directions, 8*hidden)
    # Keras order: [i, f, c, o], ONNX order: [i, o, f, c]


    def keras_to_onnx_lstm(fw_kernel, fw_recurrent, fw_bias, bw_kernel, bw_recurrent, bw_bias, hidden_size):
        """Convert Keras bidirectional LSTM weights to ONNX format"""
        def reorder(w, hidden):
            # Keras: [i, f, c, o] -> ONNX: [i, o, f, c]
            i, f, c, o = np.split(w, 4, axis=-1)
            return np.concatenate([i, o, f, c], axis=-1)

        # W: (num_directions, 4*hidden, input_size)
        fw_W = reorder(fw_kernel, hidden_size).T[np.newaxis, ...]  # (1, 4*h, input)
        bw_W = reorder(bw_kernel, hidden_size).T[np.newaxis, ...]
        W = np.concatenate([fw_W, bw_W], axis=0)

        # R: (num_directions, 4*hidden, hidden_size)
        fw_R = reorder(fw_recurrent, hidden_size).T[np.newaxis, ...]
        bw_R = reorder(bw_recurrent, hidden_size).T[np.newaxis, ...]
        R = np.concatenate([fw_R, bw_R], axis=0)

        # B: (num_directions, 8*hidden)
        # ONNX has Wb and Rb separately, Keras combines them
        fw_b = reorder(fw_bias.reshape(1, -1), hidden_size).flatten()
        bw_b = reorder(bw_bias.reshape(1, -1), hidden_size).flatten()
        zeros = np.zeros(4 * hidden_size, dtype=np.float32)
        B = np.stack([np.concatenate([fw_b, zeros]), np.concatenate([bw_b, zeros])])

        return W.astype(np.float32), R.astype(np.float32), B.astype(np.float32)


    # BiLSTM 2: input_size=64, hidden=128
    W2, R2, B2 = keras_to_onnx_lstm(
        W("bidirectional_2_0"), W("bidirectional_2_1"), W("bidirectional_2_2"),
        W("bidirectional_2_3"), W("bidirectional_2_4"), W("bidirectional_2_5"),
        hidden_size=128,
    )
    add_init("lstm2_W", W2)
    add_init("lstm2_R", R2)
    add_init("lstm2_B", B2)

    # ONNX LSTM expects (seq_len, batch, input) but we have (batch, seq_len, input)
    nodes.append(helper.make_node("Transpose", ["dense1_out"], ["lstm2_in"], perm=[1, 0, 2]))  # (40, 1, 64)
    nodes.append(helper.make_node(
        "LSTM", ["lstm2_in", "lstm2_W", "lstm2_R", "lstm2_B"], ["lstm2_out", "", ""],
        hidden_size=128, direction="bidirectional",
    ))
    # lstm2_out: (40, 2, 1, 128) -> need (1, 40, 256)
    nodes.append(helper.make_node("Transpose", ["lstm2_out"], ["lstm2_t"], perm=[2, 0, 1, 3]))  # (1, 40, 2, 128)
    add_init("lstm2_reshape", np.array([1, 40, 256], dtype=np.int64))
    nodes.append(helper.make_node("Reshape", ["lstm2_t", "lstm2_reshape"], ["lstm2_final"]))

    # --- Bidirectional LSTM 3 (units=64) ---
    W3, R3, B3 = keras_to_onnx_lstm(
        W("bidirectional_3_0"), W("bidirectional_3_1"), W("bidirectional_3_2"),
        W("bidirectional_3_3"), W("bidirectional_3_4"), W("bidirectional_3_5"),
        hidden_size=64,
    )
    add_init("lstm3_W", W3)
    add_init("lstm3_R", R3)
    add_init("lstm3_B", B3)

    nodes.append(helper.make_node("Transpose", ["lstm2_final"], ["lstm3_in"], perm=[1, 0, 2]))  # (40, 1, 256)
    nodes.append(helper.make_node(
        "LSTM", ["lstm3_in", "lstm3_W", "lstm3_R", "lstm3_B"], ["lstm3_out", "", ""],
        hidden_size=64, direction="bidirectional",
    ))
    nodes.append(helper.make_node("Transpose", ["lstm3_out"], ["lstm3_t"], perm=[2, 0, 1, 3]))
    add_init("lstm3_reshape", np.array([1, 40, 128], dtype=np.int64))
    nodes.append(helper.make_node("Reshape", ["lstm3_t", "lstm3_reshape"], ["lstm3_final"]))

    # --- Dense2: (128, 25) + softmax ---
    dense2_w = W("dense2_0")  # (128, 25)
    dense2_b = W("dense2_1")  # (25,)
    add_init("dense2_w", dense2_w)
    add_init("dense2_b", dense2_b)
    nodes.append(helper.make_node("MatMul", ["lstm3_final", "dense2_w"], ["dense2_mm"]))
    nodes.append(helper.make_node("Add", ["dense2_mm", "dense2_b"], ["dense2_add"]))
    nodes.append(helper.make_node("Softmax", ["dense2_add"], ["output"], axis=-1))

    output_tensor = helper.make_tensor_value_info("output", TensorProto.FLOAT, [1, 40, 25])

    graph = helper.make_graph(nodes, "thsr_captcha", [input_tensor], [output_tensor], initializers)
    onnx_model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
    onnx_model.ir_version = 8

    onnx.checker.check_model(onnx_model)
    output = root / "thsr_captcha.onnx"
    onnx.save(onnx_model, output)
    print(f"ONNX model saved: {output.stat().st_size} bytes ({output.stat().st_size/1024:.0f} KB)")



if __name__ == "__main__":
    main()
