import {useState} from 'react';

import {Field, FormError, humanise, SubmitButton} from './form';
import {Input} from './input';
import {Label} from './label';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from './select';
import {Switch} from './switch';

/** The subset of JSON Schema that Pydantic settings models produce. */
export interface JsonSchema {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  enum?: Array<string | number>;
  minimum?: number;
  maximum?: number;
  format?: string;
  properties?: Record<string, JsonSchema>;
  required?: string[];
}

type Values = Record<string, unknown>;

const INPUT_TYPES: Record<string, string> = {
  uri: 'url',
  email: 'email',
  password: 'password',
};

function Control({
  id,
  schema,
  value,
  required,
  onChange,
}: {
  id: string;
  schema: JsonSchema;
  value: unknown;
  required: boolean;
  onChange: (value: unknown) => void;
}) {
  if (schema.enum) {
    return (
      <Select value={String(value ?? '')} onValueChange={onChange}>
        <SelectTrigger id={id} className="sm:max-w-xs">
          <SelectValue placeholder="Choose" />
        </SelectTrigger>
        <SelectContent>
          {schema.enum.map(option => (
            <SelectItem key={option} value={String(option)}>
              {String(option)}
            </SelectItem>
          ))}
        </SelectContent>
      </Select>
    );
  }
  if (schema.type === 'integer' || schema.type === 'number') {
    return (
      <Input
        id={id}
        type="number"
        className="sm:max-w-xs"
        value={value === undefined ? '' : String(value)}
        min={schema.minimum}
        max={schema.maximum}
        step={schema.type === 'integer' ? 1 : 'any'}
        required={required}
        onChange={event =>
          onChange(
            event.target.value === '' ? undefined : Number(event.target.value),
          )
        }
      />
    );
  }
  return (
    <Input
      id={id}
      type={INPUT_TYPES[schema.format ?? ''] ?? 'text'}
      value={String(value ?? '')}
      required={required}
      onChange={event => onChange(event.target.value || undefined)}
    />
  );
}

/**
 * A settings form drawn from the JSON Schema of a module's Pydantic model:
 * strings, numbers, booleans and enums. Anything else is edited as text.
 */
function SchemaForm({
  schema,
  values: initial,
  pending,
  error,
  onSubmit,
}: {
  schema: JsonSchema;
  values: Values;
  pending: boolean;
  error: Error | null;
  onSubmit: (values: Values) => void;
}) {
  const [values, setValues] = useState(initial);
  const set = (key: string, value: unknown) =>
    setValues(current => ({...current, [key]: value}));

  return (
    <form
      className="flex flex-col gap-7"
      onSubmit={event => {
        event.preventDefault();
        onSubmit(values);
      }}
    >
      {Object.entries(schema.properties ?? {}).map(([key, property]) => {
        const label = property.title ?? humanise(key);
        const value = values[key] ?? property.default;
        if (property.type === 'boolean') {
          return (
            <div key={key} className="flex items-start justify-between gap-6">
              <div className="space-y-1.5">
                <Label htmlFor={key}>{label}</Label>
                {property.description && (
                  <p className="text-[0.8125rem] text-muted-foreground">
                    {property.description}
                  </p>
                )}
              </div>
              <Switch
                id={key}
                checked={Boolean(value)}
                onCheckedChange={checked => set(key, checked)}
              />
            </div>
          );
        }
        return (
          <Field key={key} label={label} hint={property.description}>
            {id => (
              <Control
                id={id}
                schema={property}
                value={value}
                required={schema.required?.includes(key) ?? false}
                onChange={next => set(key, next)}
              />
            )}
          </Field>
        );
      })}
      <FormError error={error} />
      <SubmitButton pending={pending} className="self-start">
        Save settings
      </SubmitButton>
    </form>
  );
}

export {SchemaForm};
