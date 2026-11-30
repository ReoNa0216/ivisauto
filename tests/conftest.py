from pathlib import Path

import numpy as np
import pytest
from PIL import Image


def paint_scene(shape, objects, *, rack=False):
    y, x = np.ogrid[:shape[0], :shape[1]]
    photo = np.full(shape, 950, dtype=np.uint16)
    counts = np.full(shape, 22, dtype=np.uint16)
    if rack:
        photo[:int(shape[0] * 0.12), 4:-4] = 4000
        counts[:int(shape[0] * 0.12), 4:-4] = 1300
    for cx, cy, rx, ry, brightness in objects:
        inside = ((x + 0.5 - cx) / rx) ** 2 + ((y + 0.5 - cy) / ry) ** 2 <= 1
        photo[inside] = 220 if brightness > 500 else 2250
        counts[inside] = brightness
    return photo, counts


@pytest.fixture
def make_sequence():
    def make(
        root: Path, *, name="PKI123_SEQ", folder="2h_in_vivo", photo=None, counts=None, reference="uniform",
        bias=70, bias_image=True, subtype="fluorescent", raw_group="G1", raw_comment="L-11,12,13-R",
        analyzed=None, lum_settings=(13.2, 2, 2, 0.5), ref_settings=(13.2, 2, 2, 0.25), camera=None,
    ):
        if counts is None:
            counts = np.full((96, 96), 200, dtype=np.uint16)
        if photo is None:
            photo = np.full(counts.shape, 1000, dtype=np.uint16)
        sequence = root / folder / name
        click = sequence / (name.removesuffix("_SEQ") + "_001")
        click.mkdir(parents=True)
        bias_values = np.broadcast_to(bias, counts.shape).astype(np.uint16)
        Image.fromarray((counts.astype(np.int32) + bias_values).astype(np.uint16)).save(click / "luminescent.TIF")
        # The acquisition's photograph spans the same FOV with twice the linear resolution.
        Image.fromarray(photo.repeat(2, axis=0).repeat(2, axis=1)).save(click / "photograph.TIF")
        if bias_image:
            Image.fromarray(bias_values.copy()).save(click / "readbiasonly.TIF")
        if isinstance(reference, str):
            reference = np.full((counts.shape[0] * 2, counts.shape[1] * 2), 1920, dtype=np.uint16)
        if reference is not None:
            Image.fromarray(reference).save(click / "FluorescentReference.TIF")
        (sequence / "SequenceInfo.txt").write_text("*** Sequence:\nCount:\t1\n", encoding="utf-8")
        Image.fromarray(np.zeros((10, 10), dtype=np.uint8)).save(sequence / f"{name}.PNG")

        def capture(values):
            fov, binning, aperture, exposure = values
            return (
                f"Field of View:\t{fov} cm\nBinning Factor:\t{binning} x {binning}\n"
                f"f Number:\tf/{aperture}\nLuminescent Exposure (Seconds):\t{exposure}\n"
            )

        camera_defaults = {
            "Shelf Position A FOV": "4", "Shelf Position B FOV": "6.6",
            "Shelf Position C FOV": "13.2", "Shelf Position D FOV": "22",
            "Coef C-ccd at FOV 13.2, f2": "4800",
            "Shelf Position C FF5 f/2 Coefs": "1, 0, 0, 0, 0, 0, 0",
            "ND factor for 745": "0.009471",
            "Spectral Imaging Filter 800": "805, 30, 0.72, 0.65, 0.01",
            "Spectral Imaging Excitation 745": "742.5, 20, 1.33, 0.003",
        }
        camera_defaults.update(camera or {})
        metadata = (
            "# Synthetic IVIS fixture\n*** luminescent image:\n" + capture(lum_settings)
            + f"Read Bias Level:\t{int(bias_values[0, 0])}\nImage Subtype:\t{subtype}\n"
            + "Excitation filter:\t745 nm\nEmission filter:\t800 nm\nProbe:\tNIR\nSubject size:\tMouse\n"
            + "Acquisition Date:\t2026-11-12\nAcquisition Time:\t14:20:01\n"
            + "*** fluorescent reference image:\n" + capture(ref_settings)
            + "*** Camera System Info:\n" + "".join(f"{key}:\t{value}\n" for key, value in camera_defaults.items())
            + "*** Graph Controls:\nRaw Color Table Min:\t1e5\nRaw Color Table Max:\t3e10\nColor Table:\tYellowHot\n"
            + "Color Table Min:\t1e5\nColor Table Max:\t2e7\nIntensity Calibration:\tOn\n"
            + "Background:\tOff\nCosmic:\tOn\nFlat Field:\tOn\n"
            + "*** User Label Name Set:\nUser:\tLab\nExperiment:\tFixture\n"
            + f"Group:\t{raw_group}\nComment1:\t{raw_comment}\n"
        )
        (click / "ClickInfo.txt").write_text(metadata, encoding="utf-8-sig")
        if analyzed:
            (click / "AnalyzedClickInfo.txt").write_text(analyzed, encoding="utf-16")
        return click
    return make


@pytest.fixture
def live_batch(tmp_path, make_sequence):
    root = tmp_path / "acquisitions"
    objects = [(18, 60, 10, 20, 750), (49, 62, 11, 21, 510), (80, 61, 9, 19, 390)]
    photograph, counts = paint_scene((96, 96), objects, rack=True)
    make_sequence(root, photo=photograph, counts=counts)
    make_sequence(root, name="PKI124_SEQ", folder="6h_in_vivo", photo=photograph, counts=counts + 50)
    make_sequence(
        root, name="PKI125_SEQ", folder="6h_in_vivo", photo=photograph, counts=counts + 140,
        raw_comment="L-11,12,13-R, R2",
    )
    return root
