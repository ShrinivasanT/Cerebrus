# Robot Arm Design Document

Acme Robotics, Engineering. Status: draft for review. All names and figures are fictional.

## Overview

The Acme robot arm is a six-axis arm for light bench work. This document describes the joint
layout, the gripper, and the torque budget for each joint.

## Joints and torque budget

Each joint uses a brushless motor with a harmonic reducer. The robot arm must hold its rated
payload at full reach, so torque is sized from the shoulder outward.

| Joint | Peak torque (Nm) | Notes |
| --- | --- | --- |
| Base | 40 | Yaw axis |
| Shoulder | 90 | Sizing driver for torque |
| Elbow | 55 | |
| Wrist (3 axes) | 12 | Shared housing |

Torque limits are enforced in firmware. A joint that exceeds its torque limit for more than
200 ms triggers a safe stop of the robot arm.

## Gripper

The gripper is a two-finger parallel design with a belt drive. Grip force is set by motor
current, so the gripper controller reports torque as an estimate of force. Fingertips are
swappable: soft pads for delicate parts, hard pads for metal parts.

## Control

The robot arm controller runs a fixed 1 kHz loop. The gripper has its own 500 Hz loop and
receives open and close commands over a serial link.

## Open questions

- Can the gripper share the wrist cable run without raising wrist torque?
- Which reducer supplier should we use for the robot arm shoulder?
