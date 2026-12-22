import os.path

import numpy as np
import sensormotion as sm
import matplotlib.pyplot as plt


def draw_lines(line1, line2, label1, label2, save_path):
    # 创建时间轴
    time_axis = np.arange(len(line1))

    # 创建图表
    plt.figure(figsize=(14, 8))

    # 绘制两条曲线
    plt.plot(time_axis, line1, label=label1,
             color='blue', linewidth=2, alpha=0.8)
    plt.plot(time_axis, line2, label=label2,
             color='red', linewidth=2, alpha=0.8)

    # 设置图表属性
    plt.xlabel('Time point', fontsize=12)
    plt.ylabel('Signal Value', fontsize=12)
    plt.legend(fontsize=12)
    plt.grid(True, alpha=0.3)

    # if save_path is not None:
    #     plt.savefig(save_path, dpi=300)
    # 显示图表
    plt.tight_layout()
    plt.show()


def pixel_coordinates(norm_x, norm_y, width, height):
    """
       坐标转换
       :param norm_x: 归一化后x坐标
       :param norm_y: 归一化后y坐标
       :param width: 图像宽度
       :param height: 图像高度
       :return:
       """
    if not (0 <= norm_x <= 1) or not (0 <= norm_y <= 1):
        return None
    x_px = min(int(norm_x * width), width - 1)
    y_px = min(int(norm_y * height), height - 1)
    return x_px, y_px


def pixel_camera_coords(x, y, Z, fx, fy, cx, cy):
    X = (x - cx) * Z / fx
    Y = (y - cy) * Z / fy
    return X, Y, Z


def vectors_to_angle(vector1, vector2) -> float:
    """
    计算两个向量之间的夹角
    :param vector1:
    :param vector2:
    :return:
    """
    x = np.dot(vector1, -vector2) / (np.linalg.norm(vector1) * np.linalg.norm(vector2))
    if x == 0.0:
        return 90
    theta = np.degrees(np.arccos(x))
    return 180 - theta


def landmark_to_angle(pose_param):
    """
    计算单次姿态的所有点的检测夹角
    :param pose_param: 单次姿态的所有节点
    :return:
    """
    (NOSE, LEFT_EYE_INNER, LEFT_EYE, LEFT_EYE_OUTER, RIGHT_EYE_INNER, RIGHT_EYE, RIGHT_EYE_OUTER, LEFT_EAR,
     RIGHT_EAR, MOUTH_LEFT, MOUTH_RIGHT, LEFT_SHOULDER, RIGHT_SHOULDER, LEFT_ELBOW, RIGHT_ELBOW, LEFT_WRIST,
     RIGHT_WRIST, LEFT_PINKY, RIGHT_PINKY, LEFT_INDEX, RIGHT_INDEX, LEFT_THUMB, RIGHT_THUMB, LEFT_HIP, RIGHT_HIP,
     LEFT_KNEE, RIGHT_KNEE, LEFT_ANKLE, RIGHT_ANKLE, LEFT_HEEL, RIGHT_HEEL, LEFT_FOOT_INDEX, RIGHT_FOOT_INDEX) = range(
        33)

    # x轴左右肩关节角度:
    tag_LShouder = 1
    tag_RShouder = 1
    LShouder_coor = pose_param[LEFT_SHOULDER]
    RShouder_coor = pose_param[RIGHT_SHOULDER]
    LElbow_coor = pose_param[LEFT_ELBOW]
    RElbow_coor = pose_param[RIGHT_ELBOW]

    if LShouder_coor[0] > LElbow_coor[0]:
        tag_LShouder = -1
    if RShouder_coor[0] < RElbow_coor[0]:
        tag_RShouder = -1

    LShouder_RShouder_vector = LShouder_coor - RShouder_coor
    RShouder_LShouder_vector = RShouder_coor - LShouder_coor
    LShouder_LElbow_coor_vector = LShouder_coor - LElbow_coor
    RShouder_RElbow_coor_vector = RShouder_coor - RElbow_coor
    LShouderX_angle = vectors_to_angle(LShouder_RShouder_vector, LShouder_LElbow_coor_vector) * tag_LShouder
    RShouderX_angle = vectors_to_angle(RShouder_LShouder_vector, RShouder_RElbow_coor_vector) * tag_RShouder

    # y轴左右肩关节角度:
    Nose_coor = pose_param[NOSE]
    LHip_coor = pose_param[LEFT_HIP]
    RHip_coor = pose_param[RIGHT_HIP]
    midHip_coor = (LHip_coor + RHip_coor) / 2

    Nose_midHip_vector = Nose_coor - midHip_coor
    LShouderY_angle = vectors_to_angle(Nose_midHip_vector, LShouder_LElbow_coor_vector)
    RShouderY_angle = vectors_to_angle(Nose_midHip_vector, RShouder_RElbow_coor_vector)

    # 左右肘关节角度:
    LWrist_coor = pose_param[LEFT_WRIST]
    RWrist_coor = pose_param[RIGHT_WRIST]
    LElbow_LShouder_coor_vector = LElbow_coor - LShouder_coor
    RElbow_RShouder_coor_vector = RElbow_coor - RShouder_coor
    LElbow_LWrist_coor_vector = LElbow_coor - LWrist_coor
    RElbow_RWrist_coor_vector = RElbow_coor - RWrist_coor

    LWrist_angle = 180 - vectors_to_angle(LElbow_LShouder_coor_vector, LElbow_LWrist_coor_vector)
    RWrist_angle = 180 - vectors_to_angle(RElbow_RShouder_coor_vector, RElbow_RWrist_coor_vector)

    # 左右髋关节角度:
    tag_LHip = 1
    tag_RHip = 1
    LKnee_coor = pose_param[LEFT_KNEE]
    RKnee_coor = pose_param[RIGHT_KNEE]

    if LHip_coor[0] > LKnee_coor[0]:
        tag_LHip = -1
    if RHip_coor[0] < RKnee_coor[0]:
        tag_RHip = -1

    Nose_midHip_vector = Nose_coor - midHip_coor
    LHip_LKnee_vector = LHip_coor - LKnee_coor
    RHip_RKnee_vector = RHip_coor - RKnee_coor
    LHip_angle = vectors_to_angle(Nose_midHip_vector, LHip_LKnee_vector) * tag_LHip
    RHip_angle = vectors_to_angle(Nose_midHip_vector, RHip_RKnee_vector) * tag_RHip

    # 左右膝关节角度:
    LAnkle_coor = pose_param[LEFT_ANKLE]
    RAnkle_coor = pose_param[RIGHT_ANKLE]

    LKnee_LHip_vector = LKnee_coor - LHip_coor
    LKnee_LAnkle_vector = LKnee_coor - LAnkle_coor
    RKnee_RHip_vector = RKnee_coor - RHip_coor
    RKnee_RAnkle_vector = RKnee_coor - RAnkle_coor

    LAnkle_angle = 180 - vectors_to_angle(LKnee_LHip_vector, LKnee_LAnkle_vector)
    RAnkle_angle = 180 - vectors_to_angle(RKnee_RHip_vector, RKnee_RAnkle_vector)

    dict_angles = {"LHip_angle": LHip_angle, "RHip_angle": RHip_angle,
                   "LAnkle_angle": LAnkle_angle, "RAnkle_angle": RAnkle_angle,
                   "LShouderX_angle": LShouderX_angle, "RShouderX_angle": RShouderX_angle,
                   "LShouderY_angle": LShouderY_angle, "RShouderY_angle": RShouderY_angle,
                   "LWrist_angle": LWrist_angle, "RWrist_angle": RWrist_angle}

    return dict_angles


def landmark_to_distance(pose_param):
    """
    计算单次姿态的所有点的检测夹角
    :param pose_param: 单次姿态的所有节点
    :return:
    """
    (NOSE, LEFT_EYE_INNER, LEFT_EYE, LEFT_EYE_OUTER, RIGHT_EYE_INNER, RIGHT_EYE, RIGHT_EYE_OUTER, LEFT_EAR,
     RIGHT_EAR, MOUTH_LEFT, MOUTH_RIGHT, LEFT_SHOULDER, RIGHT_SHOULDER, LEFT_ELBOW, RIGHT_ELBOW, LEFT_WRIST,
     RIGHT_WRIST, LEFT_PINKY, RIGHT_PINKY, LEFT_INDEX, RIGHT_INDEX, LEFT_THUMB, RIGHT_THUMB, LEFT_HIP, RIGHT_HIP,
     LEFT_KNEE, RIGHT_KNEE, LEFT_ANKLE, RIGHT_ANKLE, LEFT_HEEL, RIGHT_HEEL, LEFT_FOOT_INDEX, RIGHT_FOOT_INDEX) = range(
        33)

    # 计算足尖距离
    LFOOT_coor = pose_param[LEFT_FOOT_INDEX]
    RFOOT_coor = pose_param[RIGHT_FOOT_INDEX]
    distance_foot = np.linalg.norm(LFOOT_coor - RFOOT_coor)

    # 计算足跟距离
    LHEEL_coor = pose_param[LEFT_HEEL]
    RHEEL_coor = pose_param[RIGHT_HEEL]
    distance_heel = np.linalg.norm(LHEEL_coor - RHEEL_coor)

    dict_distances = {"distance_foot": distance_foot, "distance_heel": distance_heel}

    return dict_distances


def calculateAccelerationList(y_list, sampling_rate):
    y = np.asarray(y_list, dtype=np.float32)
    if len(y) < 3:
        return np.zeros(max(0, len(y) - 1), dtype=np.float32)
    dt = 1 / sampling_rate
    velocity = np.gradient(y, dt)
    acceleration = np.gradient(velocity, dt)
    return np.abs(acceleration)


def lowpass_or_smooth(values, sampling_rate):
    values = np.asarray(values, dtype=np.float32)
    if len(values) < 8:
        return values

    cutoff = min(10.0, sampling_rate * 0.35)
    if cutoff <= 0 or cutoff >= sampling_rate / 2:
        window = max(3, int(sampling_rate * 0.08))
        kernel = np.ones(window, dtype=np.float32) / window
        return np.convolve(values, kernel, mode="same")

    try:
        b, a = sm.signal.build_filter(cutoff, sampling_rate, 'low', filter_order=2)
        return sm.signal.filter_signal(b, a, values)
    except Exception:
        window = max(3, int(sampling_rate * 0.08))
        kernel = np.ones(window, dtype=np.float32) / window
        return np.convolve(values, kernel, mode="same")


def adaptive_binary(signal):
    y = np.asarray(signal, dtype=np.float32)
    if len(y) == 0:
        return y.astype(int)

    median = np.median(y)
    mad = np.median(np.abs(y - median))
    p50, p90 = np.percentile(y, [50, 90])
    threshold = median + max(1.4826 * mad * 1.5, (p90 - p50) * 0.35, np.max(y) * 0.08)
    active = y > threshold

    active_ratio = np.mean(active)
    if active_ratio < 0.03:
        active = y > np.percentile(y, 70)
    elif active_ratio > 0.70:
        active = y > np.percentile(y, 85)

    return active.astype(int)


def repair_y_hf(y_hf, threshold):
    """
    修复y_hf数组，确保只包含0,1,2且满足状态转移规则
    规则: 0→1→2 || 2→1→0 || 0->2 || 2->0
    删除: 过小的步态区间
    """
    points = []
    repaired = y_hf.copy()
    for i in range(1, len(y_hf)):
        if y_hf[i - 1] != y_hf[i]:
            points.append(i)

    for i in range(1, len(points) - 1):
        if y_hf[points[i]] == 1:
            if y_hf[points[i - 1]] == 0 and y_hf[points[i + 1]] == 0:
                repaired[points[i]:points[i + 1]] = 0
            if y_hf[points[i - 1]] == 2 and y_hf[points[i + 1]] == 2:
                repaired[points[i]:points[i + 1]] = 2

    return repaired


def remove_short_ones(y_hf, min_length=10):
    y = y_hf.copy()
    n = len(y)
    start = None

    for i in range(n):
        if y[i] == 2:
            if start is None:
                start = i  # 连续1段的开始
        else:
            if start is not None:
                length = i - start
                if length < min_length:
                    y[start:i] = 0  # 将这一段短的1置为0
                start = None
    # 处理数组末尾如果还有连续1
    if start is not None:
        length = n - start
        if length < min_length:
            y[start:n] = 0

    return y


def find_edges(y):
    y_up = []  # 0 to 2
    y_down = []  # 2 to 0

    for i in range(1, len(y)):
        if y[i - 1] == 0 and y[i] == 2:
            y_up.append(i)
        elif y[i - 1] == 2 and y[i] == 0:
            y_down.append(i)
    return y_up, y_down


def get_gait_cycle(y_hf_1, y_hf_2, frame_time, start_time):
    y_1_up, y_1_down = find_edges(y_hf_1)
    y_2_up, y_2_down = find_edges(y_hf_2)
    try:
        y_1_up = y_1_up[next((i for i, v in enumerate(y_1_up) if v > y_1_down[0]), len(y_1_up)):]
        y_2_up = y_2_up[next((i for i, v in enumerate(y_2_up) if v > y_1_down[0]), len(y_2_up)):]
        y_2_down = y_2_down[next((i for i, v in enumerate(y_2_down) if v > y_2_up[0]), len(y_2_down)):]

        all_get_dict = []
        for i in range(0, len(y_1_down) - 1):
            temp = 0
            left_swing = 0
            get_dict = {}
            for up2, down2 in zip(y_2_up, y_2_down):
                if y_1_down[i] <= up2 and down2 <= y_1_down[i + 1]:
                    temp = temp + 1
                    left_swing = (down2 - up2) * frame_time
                if temp > 1:
                    left_swing = -1
                    break

            if left_swing > 0:
                get_dict["st"] = start_time + y_1_down[i] * frame_time
                get_dict["ed"] = start_time + y_1_down[i + 1] * frame_time
                get_dict["circle"] = get_dict["ed"] - get_dict["st"]
                get_dict["left_sw"] = left_swing
                get_dict["left_st"] = get_dict["circle"] - get_dict["left_sw"]
                get_dict["right_st"] = (y_1_up[i] - y_1_down[i]) * frame_time
                get_dict["right_sw"] = get_dict["circle"] - get_dict["right_st"]
                all_get_dict.append(get_dict)
        sp = y_1_down[-1] - 5
        return sp, start_time + sp * frame_time, all_get_dict
    except IndexError:
        return False, start_time, False


def realtime_analysis(left_heel_y, right_heel_y, left_foot_y, right_foot_y, sampling_rate, start_time):
    """
    3D空间下对左右后跟和左右足尖的加速度进行分解
    """
    accelerations_heel_left = calculateAccelerationList(left_heel_y, sampling_rate)
    accelerations_heel_right = calculateAccelerationList(right_heel_y, sampling_rate)
    accelerations_foot_left = calculateAccelerationList(left_foot_y, sampling_rate)
    accelerations_foot_right = calculateAccelerationList(right_foot_y, sampling_rate)

    y_h_left = lowpass_or_smooth(accelerations_heel_left, sampling_rate)
    y_h_right = lowpass_or_smooth(accelerations_heel_right, sampling_rate)
    y_f_left = lowpass_or_smooth(accelerations_foot_left, sampling_rate)
    y_f_right = lowpass_or_smooth(accelerations_foot_right, sampling_rate)

    y_h_left_binary = adaptive_binary(y_h_left)
    y_f_left_binary = adaptive_binary(y_f_left)
    y_h_right_binary = adaptive_binary(y_h_right)
    y_f_right_binary = adaptive_binary(y_f_right)

    y_hf_left = repair_y_hf(y_h_left_binary + y_f_left_binary, 10)
    y_hf_right = repair_y_hf(y_h_right_binary + y_f_right_binary, 10)

    # draw_lines(y_hf_left, y_hf_right, "left_heel_foot_yAcceleration", "right_heel_foot_yAcceleration",
    #            os.path.join(save_path, "hf_yA1.jpg"))

    y_hf_left = np.where(y_hf_left == 1, 2, y_hf_left)
    y_hf_right = np.where(y_hf_right == 1, 2, y_hf_right)

    # draw_lines(y_hf_left, y_hf_right, "left_heel_foot_yAcceleration", "right_heel_foot_yAcceleration",
    #            os.path.join(save_path, "hf_yA2.jpg"))

    min_length = max(3, int(sampling_rate * 0.08))
    y_hf_left = remove_short_ones(y_hf_left, min_length=min_length)
    y_hf_right = remove_short_ones(y_hf_right, min_length=min_length)

    # draw_lines(y_hf_left, y_hf_right, "left_heel_foot_yAcceleration", "right_heel_foot_yAcceleration",
    #            os.path.join(save_path, "hf_yA3.jpg"))

    frame_time = 1 / sampling_rate
    sp, new_start_time, get_dict = get_gait_cycle(y_hf_right, y_hf_left, frame_time, start_time)
    return sp, new_start_time, get_dict
