"""CLI script to train and evaluate the synthetic SmartDialer answer-probability model."""
import json

from smartdialer.ml.trainer import train_and_evaluate


def main() -> None:
    meta = train_and_evaluate()
    print(
        json.dumps(
            {
                "model_version": meta["model_version"],
                "algorithm": meta["algorithm"],
                "is_synthetic_data": meta["is_synthetic_data"],
                "winner_metrics": meta["winner_metrics"],
                "constant_baseline_brier": meta["constant_baseline_brier"],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
