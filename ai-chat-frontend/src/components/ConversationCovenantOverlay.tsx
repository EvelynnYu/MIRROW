import React from 'react';
import type { CovenantReservationKind } from '../hooks/useConversationCovenant';

interface Props {
  countdown: string | null;
  activationNotice: boolean;
  cancelPromptOpen: boolean;
  reservationKind?: CovenantReservationKind;
  onOpenCancelPrompt: () => void;
  onCloseCancelPrompt: () => void;
  onConfirmCancel: () => void;
}

const ConversationCovenantOverlay: React.FC<Props> = ({
  countdown,
  activationNotice,
  cancelPromptOpen,
  reservationKind = '',
  onOpenCancelPrompt,
  onCloseCancelPrompt,
  onConfirmCancel,
}) => (
  <>
    {countdown !== null && (
      <button
        type="button"
        className="covenant-countdown"
        onClick={onOpenCancelPrompt}
        title="点击可取消自动结束"
      >
        {countdown}
      </button>
    )}

    {activationNotice && (
      <div className="covenant-activation-notice" role="status">
        {reservationKind === 'auto_sleep' ? '已识别可能入睡，将自动开启日结' : '晚安约定已生效'}
      </div>
    )}

    {cancelPromptOpen && (
      <div className="covenant-cancel-overlay" onClick={onCloseCancelPrompt}>
        <div className="covenant-cancel-dialog" role="dialog" aria-modal="true" aria-labelledby="covenant-cancel-title" onClick={event => event.stopPropagation()}>
          <div id="covenant-cancel-title" className="covenant-cancel-title">
            {reservationKind === 'auto_sleep' ? '取消这次自动日结？' : '取消这次倒计时？'}
          </div>
          <p>
            {reservationKind === 'auto_sleep'
              ? '取消后，本次不会自动日结。之后重新入睡或发晚安仍可触发。'
              : '取消后，本次不会自动结束聊天。之后的新消息仍可再次触发约定。'}
          </p>
          <div className="covenant-cancel-actions">
            <button type="button" className="btn-secondary" onClick={onCloseCancelPrompt}>继续倒计时</button>
            <button type="button" className="btn-primary" onClick={onConfirmCancel}>确认取消</button>
          </div>
        </div>
      </div>
    )}
  </>
);

export default ConversationCovenantOverlay;
