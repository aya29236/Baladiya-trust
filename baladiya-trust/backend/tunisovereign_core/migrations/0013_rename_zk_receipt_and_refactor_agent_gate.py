from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tunisovereign_core", "0012_externalcontextevent_agentloopexecution_and_more"),
    ]

    operations = [
        migrations.RenameModel(
            old_name="OnChainZKReceipt",
            new_name="OnChainCommitmentReceipt",
        ),
        migrations.RenameField(
            model_name="onchaincommitmentreceipt",
            old_name="zk_commitment_hash",
            new_name="commitment_hash",
        ),
        migrations.RenameField(
            model_name="onchaincommitmentreceipt",
            old_name="voter_nullifier_hash",
            new_name="nullifier_hash",
        ),
        migrations.AlterField(
            model_name="onchaincommitmentreceipt",
            name="is_verified_on_chain",
            field=models.BooleanField(default=False),
        ),
        migrations.AlterField(
            model_name="onchaincommitmentreceipt",
            name="agent_execution",
            field=models.OneToOneField(
                on_delete=models.deletion.CASCADE,
                related_name="commitment_receipt",
                to="tunisovereign_core.agentloopexecution",
            ),
        ),
        migrations.AddField(
            model_name="agentloopexecution",
            name="status",
            field=models.CharField(
                choices=[
                    ("AWAITING_APPROVAL", "Awaiting human approval"),
                    ("SETTLED", "Approved and commitment anchored"),
                    ("ANCHOR_FAILED", "Approved but on-chain anchoring failed"),
                    ("REJECTED", "Rejected by human approver"),
                    ("BLOCKED", "Blocked by policy violation"),
                ],
                default="AWAITING_APPROVAL",
                max_length=24,
            ),
        ),
        migrations.AddField(
            model_name="agentloopexecution",
            name="human_approver",
            field=models.CharField(blank=True, max_length=150),
        ),
        migrations.AddField(
            model_name="agentloopexecution",
            name="human_decision_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="agentloopexecution",
            name="human_decision_note",
            field=models.TextField(blank=True),
        ),
        migrations.AlterField(
            model_name="agentloopexecution",
            name="confidence_score",
            field=models.FloatField(blank=True, default=None, null=True),
        ),
        migrations.AlterField(
            model_name="anomalyandforecastevent",
            name="isolation_forest_score",
            field=models.FloatField(blank=True, default=None, null=True),
        ),
    ]
