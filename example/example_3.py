import storq


def main() -> None:
    config = storq.WorkloadConfig()
    config.random_seed = 42
    config.operation_count = 20
    config.transaction_count = 4
    config.key_distribution = storq.KeyDistribution.Sequential
    config.scheduling_policy = storq.SchedulingPolicy.Sequential

    transactions = storq.TransactionGenerator(config).generate()
    oracle = storq.TransactionOracle()

    for transaction in transactions:
        oracle.register_transaction(transaction)
        if transaction.expects_commit:
            oracle.record_commit(
                transaction.transaction_id,
                transaction.commit_synchronized,
            )
        else:
            oracle.record_rollback(transaction.transaction_id)

    print("Generated transactions:", len(transactions))
    for expected in oracle.history:
        print(expected.transaction_id, expected.expected_state)

    if transactions:
        print("First transaction:", transactions[0].operations)

    print(
        "Note: generated operations describe workload intent; "
        "Storq does not execute them against SQLite.",
    )


if __name__ == "__main__":
    main()
